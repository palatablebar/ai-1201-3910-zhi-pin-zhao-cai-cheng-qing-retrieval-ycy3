"""收紧控制面：从回执库读取本代际反馈、产出并持久化决定、为新请求构造门槛。"""

from ..model import integer
from .analysis import adapt_event, evaluate, observation_from_dict, scope_for
from .contracts import SupportGate, TighteningRules
from .store import TighteningStore


class TighteningController:
    def __init__(self, location, receipts):
        self.store = TighteningStore(location)
        self.receipts = receipts

    # ---- 决定面 -------------------------------------------------------

    def review(self, epoch, payload):
        rules = TighteningRules.parse(payload or {})
        at = payload.get('at') if isinstance(payload, dict) else None
        if at is not None:
            at = integer(at, 'at cutoff')
        inline = payload.get('events') if isinstance(payload, dict) else None
        if isinstance(inline, list):
            observations = [observation_from_dict(item) for item in inline]
            source = 'inline'
        else:
            events = self.receipts.feedback_events(epoch, 0, 9007199254740991)
            observations = [adapt_event(row) for row in events]
            source = 'journal'
        plan = evaluate(observations, rules, at=at, epoch=epoch,
                        operator=(payload or {}).get('operator', 'shift-desk'))
        plan['source'] = source
        return self.store.save(plan)

    def plan_for(self, epoch):
        return self.store.get(epoch)

    def status(self, epoch):
        return {'epoch': epoch, 'plan': self.plan_for(epoch)}

    def release(self, epoch):
        return self.store.release(epoch)

    # ---- 执行面 -------------------------------------------------------

    @staticmethod
    def clause_keys(plan):
        if not plan:
            return frozenset()
        return frozenset(target['key'] for target in plan.get('clauses', ()))

    def gate_for(self, snapshot, request, plan=None, candidates=()):
        """为一次新请求构造追问支撑门槛（不修改候选池）。"""
        scope = scope_for(snapshot, request, candidates)
        plan = plan if plan is not None else self.plan_for(snapshot.epoch)
        if not plan or not plan.get('questions'):
            return SupportGate.inactive(scope)

        rules = TighteningRules.from_dict(plan.get('rules', {}))
        matched = []
        for target in plan['questions']:
            aliases = set(target.get('match_scopes') or ())
            if (scope['question'] == target['key']
                    or (scope['topic'] and scope['topic'] in aliases)
                    or (scope['contract'] and scope['contract'] in aliases)):
                matched.append(target)
        if not matched:
            return SupportGate.inactive(scope)
        return SupportGate(
            active=True,
            scope=scope,
            question_targets=tuple(matched),
            clause_keys=self.clause_keys(plan),
            min_passage=rules.reliable_min_passage,
            min_terms=rules.reliable_min_terms,
        )

    def quarantine(self, candidates, plan, scope):
        """隔离被点名的缺支撑条款。

        返回 ``(保留候选, {原因: 数量}, 被隔离的键)``。隔离是代际级的定向
        动作：名单外的长尾条款不受影响；代际切换后旧决定不再生效。
        """
        keys = self.clause_keys(plan)
        if not keys:
            return list(candidates), {}, []
        kept, removed = [], []
        for candidate in candidates:
            if candidate.key in keys:
                removed.append(candidate.key)
            else:
                kept.append(candidate)
        counts = {'TIGHTENED_CLAUSE_QUARANTINE': len(removed)} if removed else {}
        return kept, counts, sorted(set(removed))
