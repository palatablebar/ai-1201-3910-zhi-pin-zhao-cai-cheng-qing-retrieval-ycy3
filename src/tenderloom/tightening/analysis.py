"""收紧判定的纯函数层：从窗内反馈观测计算定向名单。

不依赖 SQLite / HTTP，便于单测与班次重放；输入是 :class:`FeedbackObservation`
列表，输出可直接 JSON 序列化的收紧决定。
"""

from collections import defaultdict
from dataclasses import dataclass
import json

from ..model import ContractError
from ..tender_passages.contracts import normalized
from ..tender_passages.extract import FOLLOWUPS
from .contracts import PLAN_SCHEMA, TighteningRules


@dataclass(frozen=True)
class FeedbackObservation:
    run: str
    observed_at: int
    failed: bool
    lane: str = 'standard'
    question: str | None = None
    topic: str | None = None
    contract: str | None = None
    clauses: tuple = ()
    raw_query: str = ''
    raw_follow_up: str = ''


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def adapt_event(row):
    """把 ``Receipts.feedback_events`` 的一行适配为观测。

    归属维度优先取决定落库时写入的 ``attribution``；旧回执或缺字段时退化为
    从答复引文/展示条目反推条款，追问维度缺失则不参与追问定向
    （无法归属的反馈不应触发任何追问收紧）。
    """
    content = row.get('content') if isinstance(row, dict) else None
    content = content if isinstance(content, dict) else {}
    attribution = content.get('attribution')
    attribution = attribution if isinstance(attribution, dict) else {}

    question = _text(attribution.get('question')) or _text(content.get('question'))
    topic = _text(attribution.get('topic')) or _text(content.get('topic'))
    contract = _text(attribution.get('contract')) or _text(content.get('contract'))

    clauses = []
    for quote in content.get('citations') or ():
        if isinstance(quote, dict):
            key = _text(quote.get('document'))
            if key and key not in clauses:
                clauses.append(key)
    if not clauses:
        for item in content.get('items') or ():
            if isinstance(item, dict):
                key = _text(item.get('key'))
                if key and key not in clauses:
                    clauses.append(key)

    return FeedbackObservation(
        run=str(row.get('run') or ''),
        observed_at=int(row.get('feedback_at', row.get('observed_at', 0)) or 0),
        failed=bool(row.get('failed')),
        lane=str(row.get('lane') or 'standard'),
        question=question,
        topic=topic,
        contract=contract,
        clauses=tuple(clauses),
        raw_query=_text(attribution.get('query')) or (_text(content.get('query')) or ''),
        raw_follow_up=_text(attribution.get('follow_up')) or (_text(content.get('follow_up')) or ''),
    )


def observation_from_dict(data):
    """把内联反馈批次的一条记录适配为观测。

    接受两种形态：纯维度记录（``observed_at/failed/question/clauses/...``），
    或与 ``Receipts.feedback_events`` 同形的回执行（含 ``content`` 决定快照）。
    """
    if isinstance(data, FeedbackObservation):
        return data
    if not isinstance(data, dict):
        raise ContractError('feedback event: OBJECT_REQUIRED')
    if 'content' in data:
        row = dict(data)
        if isinstance(row.get('content'), str):
            try:
                row['content'] = json.loads(row['content'])
            except ValueError:
                row['content'] = {}
        return adapt_event(row)
    at = data.get('observed_at', data.get('at', data.get('feedback_at', 0)))
    clauses = data.get('clauses', ())
    if isinstance(clauses, str):
        clauses = (clauses,)
    return FeedbackObservation(
        run=str(data.get('run') or ''),
        observed_at=int(at or 0),
        failed=bool(data.get('failed')),
        lane=str(data.get('lane') or 'standard'),
        question=_text(data.get('question')),
        topic=_text(data.get('topic')),
        contract=_text(data.get('contract')),
        clauses=tuple(str(key) for key in clauses if key),
        raw_query=_text(data.get('query')) or '',
        raw_follow_up=_text(data.get('follow_up')) or '',
    )


def question_key_for(index, request):
    """与检索展开一致的追问主题键（别名规范化 + 承接词上文回退）。"""
    aliases = (index or {}).get('aliases', {}) if isinstance(index, dict) else {}
    question = normalized(request.query)
    canonical = aliases.get(question, question)
    context = normalized(getattr(request, 'follow_up', '') or '')
    if context and question.startswith(FOLLOWUPS):
        canonical = aliases.get(context, context)
    return canonical


def scope_for(snapshot, request, candidates=()):
    """计算一次请求的追问归属：规范查询键、facets.topic、候选条款的问题契约。"""
    question = question_key_for(getattr(snapshot, 'index', None), request)
    facets = getattr(request, 'facets', None) or {}
    topic = _text(facets.get('topic')) if isinstance(facets, dict) else None
    contracts = defaultdict(int)
    for candidate in candidates or ():
        row = getattr(candidate, 'row', None)
        attributes = (row or {}).get('attributes', {}) if isinstance(row, dict) else {}
        scope = _text(attributes.get('question_contract'))
        if scope:
            contracts[scope] += 1
    contract = max(contracts, key=contracts.get) if contracts else None
    return {'question': question, 'topic': topic, 'contract': contract}


def _empty_bucket():
    return {'samples': 0, 'failures': 0, 'scopes': set(), 'runs': set(),
            'outside_samples': 0, 'outside_failures': 0}


def _classify(kind, key, bucket, total_failures, rules):
    samples = bucket['samples']
    failures = bucket['failures']
    error_rate = round(failures / samples, 6) if samples else 0.0
    failure_share = round(failures / total_failures, 6) if total_failures else 0.0
    reasons = []
    if samples < rules.min_samples:
        reasons.append('SPARSE_SAMPLE')
    if failures < rules.min_failures:
        reasons.append('INSUFFICIENT_FAILURES')
    if error_rate < rules.min_error_rate:
        reasons.append('LOW_ERROR_RATE')
    if failure_share < rules.min_failure_share:
        reasons.append('LOW_FAILURE_SHARE')
    return {
        'target_type': kind,
        'key': key,
        'samples': samples,
        'failures': failures,
        'error_rate': error_rate,
        'failure_share': failure_share,
        'match_scopes': sorted(bucket['scopes']),
        'outside_window_failures': bucket['outside_failures'],
        'triggered': not reasons,
        'reasons': reasons,
    }


def evaluate(observations, rules=None, *, at=None, epoch=None, operator=None, decision_id=None):
    """依据窗内出错情况决定收紧名单。

    返回决定字典：``questions`` / ``clauses`` 为触发定向的目标；
    ``not_triggered`` 记录窗内但未达集中条件的目标（含稀疏原因）；
    ``stale`` 记录只有滑出窗口的旧失败的目标。

    追问与条款的归属来自每次决定落库的 ``attribution`` 与答复引文；
    名单只由本代际统计窗内的反馈集中度决定，执行层再分别用支撑门槛
    （追问）与定向隔离（条款）落地。
    """
    rules = rules or TighteningRules()
    observations = list(observations)
    if at is None:
        at = max((item.observed_at for item in observations), default=0)
    at = int(at)
    start = max(0, at - rules.window_seconds)

    inside, outside = [], []
    for item in observations:
        (inside if start <= item.observed_at < at else outside).append(item)

    total_failures = sum(1 for item in inside if item.failed)

    questions = defaultdict(_empty_bucket)
    clauses = defaultdict(_empty_bucket)
    stale_questions = defaultdict(_empty_bucket)
    stale_clauses = defaultdict(_empty_bucket)

    def scope_tags(item):
        return {tag for tag in (item.topic, item.contract) if tag}

    for item in inside:
        tags = scope_tags(item)
        if item.question:
            bucket = questions[item.question]
            bucket['samples'] += 1
            bucket['runs'].add(item.run)
            bucket['scopes'].update(tags)
            if item.failed:
                bucket['failures'] += 1
        for key in dict.fromkeys(item.clauses):
            bucket = clauses[key]
            bucket['samples'] += 1
            bucket['runs'].add(item.run)
            bucket['scopes'].update(tags)
            if item.failed:
                bucket['failures'] += 1

    for item in outside:
        tags = scope_tags(item)
        if item.question:
            bucket = stale_questions[item.question]
            bucket['outside_samples'] += 1
            bucket['scopes'].update(tags)
            if item.failed:
                bucket['outside_failures'] += 1
        for key in dict.fromkeys(item.clauses):
            bucket = stale_clauses[key]
            bucket['outside_samples'] += 1
            bucket['scopes'].update(tags)
            if item.failed:
                bucket['outside_failures'] += 1
        # 同一目标在窗内也有观测时，窗外计数挂到窗内桶上，便于审计。
        if item.question and item.question in questions:
            questions[item.question]['outside_samples'] += 1
            if item.failed:
                questions[item.question]['outside_failures'] += 1
        for key in dict.fromkeys(item.clauses):
            if key in clauses:
                clauses[key]['outside_samples'] += 1
                if item.failed:
                    clauses[key]['outside_failures'] += 1

    question_decisions = [_classify('question', key, bucket, total_failures, rules)
                          for key, bucket in sorted(questions.items())]
    clause_decisions = [_classify('clause', key, bucket, total_failures, rules)
                        for key, bucket in sorted(clauses.items())]

    triggered_questions = [item for item in question_decisions if item['triggered']]
    triggered_clauses = [item for item in clause_decisions if item['triggered']]
    not_triggered = [item for item in question_decisions + clause_decisions
                     if not item['triggered']]

    stale = []
    for kind, table in (('question', stale_questions), ('clause', stale_clauses)):
        for key, bucket in sorted(table.items()):
            if (kind == 'question' and key in questions) or (kind == 'clause' and key in clauses):
                continue
            stale.append({
                'target_type': kind,
                'key': key,
                'outside_samples': bucket['outside_samples'],
                'outside_failures': bucket['outside_failures'],
                'match_scopes': sorted(bucket['scopes']),
                'reason': 'OUTSIDE_STATISTICAL_WINDOW',
            })

    plan = {
        'schema': PLAN_SCHEMA,
        'decision_id': decision_id or f'tighten-e{epoch if epoch is not None else "?"}-c{at}-w{rules.window_seconds}',
        'epoch': epoch,
        'operator': operator or 'shift-desk',
        'at': at,
        'window_seconds': rules.window_seconds,
        'window_start': start,
        'rules': rules.as_dict(),
        'coverage': {
            'observations_in_window': len(inside),
            'failures_in_window': total_failures,
            'observations_outside_window': len(outside),
        },
        'questions': triggered_questions,
        'clauses': triggered_clauses,
        'not_triggered': not_triggered,
        'stale': stale,
        'status': 'TIGHTENING_ACTIVE' if (triggered_questions or triggered_clauses)
                  else 'NO_CONCENTRATED_TARGET',
    }
    return plan
