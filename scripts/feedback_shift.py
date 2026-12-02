#!/usr/bin/env python3
"""班次反馈定向收紧 · 端到端重放。

场景（与 sample_data/feedback_shift/register.json 配套）：

* 窗内 [11200, 13000)：追问“对色容差”（规范主题 布面色差）有 4 次集中误答，
  答复反复引用宽松口径下被弱句段带出的 ``colour-rush`` 快速放行提示；
* “织物验收”“外箱标签”各有成功观测，是不受影响的正常长尾条款；
* “补遗文号”只有 1 次失败，样本稀疏，不触发；
* “旧批次验收”的 3 次失败发生在 ~10000，已滑出统计窗，只进 stale 清单。

重放断言：收紧名单只含 布面色差 + colour-rush；收紧后新请求不再给无依据引文，
健康追问照常引用强支撑条款；同一 request_id 重试沿用原答且不新增回执。

用法：

    PYTHONPATH=src python3 scripts/feedback_shift.py [--state DIR]
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from tenderloom.flow import Desk  # noqa: E402

CUTOFF = 13000
WINDOW = 1800
SHIFT_DIR = ROOT / 'sample_data' / 'feedback_shift'
REGISTER = SHIFT_DIR / 'register.json'
TIGHTEN_PAYLOAD = json.loads((SHIFT_DIR / 'tighten.json').read_text(encoding='utf-8'))

# (request_id, query, at, outcome_at, failed, extra_request)
RUNS = [
    ('q1-bad-1', '对色容差', 12000, 12300, True, {}),
    ('q1-bad-2', '对色容差', 12100, 12400, True, {}),
    ('q1-bad-3', '对色容差', 12200, 12500, True, {}),
    ('q1-bad-4', '对色容差', 12300, 12600, True, {}),
    ('q2-ok-1', '织物验收', 12050, 12300, False, {}),
    ('q2-ok-2', '织物验收', 12150, 12400, False, {}),
    ('q2-ok-3', '织物验收', 12250, 12500, False, {}),
    ('q3-sparse-1', '补遗文号', 12400, 12600, True, {}),
    ('q4-tail-1', '外箱标签', 12100, 12300, False, {}),
    ('q4-tail-2', '外箱标签', 12200, 12400, False, {}),
    ('old-1', '旧批次验收', 9800, 9900, True, {}),
    ('old-2', '旧批次验收', 9900, 10000, True, {}),
    ('old-3', '旧批次验收', 10000, 10100, True, {}),
]


def main():
    parser = argparse.ArgumentParser(description='反馈定向收紧班次重放')
    parser.add_argument('--state', default=None, help='状态目录；默认使用临时目录')
    args = parser.parse_args()

    scratch = None
    state = Path(args.state) if args.state else Path(tempfile.mkdtemp(prefix='tenderloom-shift-'))
    if args.state is None:
        scratch = state
    desk = Desk(state)
    register = json.loads(REGISTER.read_text(encoding='utf-8'))
    publication = desk.catalog.promote(register)
    epoch = desk.status()['epoch']
    print(f'[publish] epoch={epoch} version={publication["version"]} rejected={publication["rejected"]}')
    assert not publication['rejected'], publication['rejected']

    originals = {}
    for request_id, query, at, outcome_at, failed, extra in RUNS:
        request = {'query': query, 'actor': 'desk', 'at': at, 'limit': 4,
                   'request_id': request_id, **extra}
        answer = desk.find(request)
        originals[request_id] = (request, answer)
        receipt = desk.receipts.record_outcome({
            'event': f'shift-feedback-{request_id}', 'run': request_id, 'epoch': epoch,
            'at': outcome_at, 'failed': failed,
        })
        assert receipt['duplicate'] is False

    pre_q1 = originals['q1-bad-1'][1]
    print('[pre-tighten] q1-bad-1 citations =',
          [(c['document'], c['start'], c['end']) for c in pre_q1['citations']])
    assert any(c['document'] == 'colour-rush' for c in pre_q1['citations']), \
        '宽松口径下 colour-rush 应进入误答答复'

    plan = desk.tighten(TIGHTEN_PAYLOAD)
    print('\n[tighten decision]')
    print(json.dumps({k: plan[k] for k in ('status', 'at', 'window_start', 'coverage',
                                           'questions', 'clauses', 'not_triggered', 'stale')},
                     ensure_ascii=False, indent=2))

    q_keys = [t['key'] for t in plan['questions']]
    c_keys = [t['key'] for t in plan['clauses']]
    assert q_keys == ['布面色差'], q_keys
    assert c_keys == ['colour-rush'], c_keys
    sparse = [t for t in plan['not_triggered'] if t['key'] == '补遗文号' and t['target_type'] == 'question']
    assert sparse and 'SPARSE_SAMPLE' in sparse[0]['reasons'], sparse
    stale_q = [t for t in plan['stale'] if t['key'] == '旧批次验收']
    assert stale_q and stale_q[0]['reason'] == 'OUTSIDE_STATISTICAL_WINDOW', stale_q
    print('\n[assert] 集中目标=布面色差/colour-rush；稀疏与旧失败未触发 ✓')

    def ask(request_id, query, at=CUTOFF - 10):
        return desk.find({'query': query, 'actor': 'desk', 'at': at, 'limit': 4,
                          'request_id': request_id})

    after_q1 = ask('q1-after', '对色容差')
    print('[post] q1-after status=%s decision=%s items=%s citations=%s quarantine=%s omitted=%s'
          % (after_q1['status'], after_q1['decision'],
             [i['key'] for i in after_q1['items']],
             [(c['document'], c['start'], c['end']) for c in after_q1['citations']],
             after_q1.get('tightening_quarantine'), after_q1['omitted_support']))
    assert after_q1['status'] == 'no_match'
    assert after_q1['citations'] == [] and after_q1['answer'] == ''
    assert [i['key'] for i in after_q1['items']] == []
    assert after_q1['tightening']['active'] is True
    assert after_q1['tightening']['question_targets'] == ['布面色差']
    assert after_q1.get('tightening_quarantine') == ['colour-rush']
    assert after_q1['filtered'].get('TIGHTENED_CLAUSE_QUARANTINE') == 1

    after_q2 = ask('q2-after', '织物验收')
    print('[post] q2-after items=%s citations=%s tightening_active=%s'
          % ([i['key'] for i in after_q2['items']],
             [(c['document'], c['quote'][:18]) for c in after_q2['citations']],
             after_q2['tightening']['active']))
    assert after_q2['status'] == 'ready'
    assert any(c['document'] == 'fabric-main' for c in after_q2['citations'])
    assert after_q2['tightening']['active'] is False

    after_q3 = ask('q3-after', '补遗文号')
    print('[post] q3-after items=%s citations=%s'
          % ([i['key'] for i in after_q3['items']], [c['document'] for c in after_q3['citations']]))
    assert after_q3['status'] == 'ready'
    assert any(c['document'] == 'addendum-number' for c in after_q3['citations'])
    assert after_q3['tightening']['active'] is False

    after_q4 = ask('q4-after', '外箱标签')
    assert after_q4['status'] == 'ready'
    assert any(c['document'] == 'delivery-tail' for c in after_q4['citations'])
    print('[post] q4-after 外箱标签 → delivery-tail 正常可用 ✓')

    # 同一请求号重试：沿用收紧前原答，且不新增回执。
    retry_request, retry_expected = originals['q1-bad-1']
    retried = desk.find(dict(retry_request))
    assert retried == retry_expected, '同 request_id 重试必须沿用原答'
    request_count = desk.receipts.summary(epoch)['requests']
    assert request_count == len(RUNS) + 4, (request_count, len(RUNS) + 4)
    print(f'[idempotent] q1-bad-1 重试与原答完全一致；回执总数={request_count}（13 次脚本请求 + 4 次新请求，重试未新增）✓')

    # 解除收紧后，新请求恢复宽松口径（控制面可逆）。
    released = desk.tighten({'action': 'release', 'epoch': epoch})
    assert released['released'] is True
    after_release = ask('q1-released', '对色容差', at=CUTOFF + 10)
    assert any(c['document'] == 'colour-rush' for c in after_release['citations']), \
        '解除收紧后 colour-rush 应重新可被检索引用'
    print('[release] 解除决定后新请求恢复原口径，colour-rush 重新进入答复 ✓')

    print(f'\nREPLAY_OK state={state}')
    if scratch is not None:
        print('(临时状态目录，进程结束后可删除)')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except AssertionError as error:
        print(f'REPLAY_FAILED: {error}', file=sys.stderr)
        raise
