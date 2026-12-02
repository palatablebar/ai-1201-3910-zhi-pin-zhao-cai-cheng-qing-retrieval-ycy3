import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import Request as UrlRequest, urlopen

from tenderloom.addendum_citations.service import choose_with_metrics
from tenderloom.http_api import Server
from tenderloom.model import Candidate, Request, record
from tenderloom.notice_freshness.contracts import Cohort
from tenderloom.tightening import (
    FeedbackObservation as O,
    SupportGate,
    TighteningController,
    TighteningRules,
    TighteningStore,
    adapt_event,
    evaluate,
)
from tenderloom.tightening.analysis import scope_for
from tests.fixture import Base, QUERY, REGISTRY, SAMPLE

ROOT = Path(__file__).resolve().parents[1]
SHIFT_DIR = ROOT / 'sample_data' / 'feedback_shift'
SHIFT_REGISTER = json.loads((SHIFT_DIR / 'register.json').read_text(encoding='utf-8'))


def obs(run, at, failed, question=None, clauses=(), topic=None, contract=None):
    return O(run=run, observed_at=at, failed=failed, question=question,
             clauses=tuple(clauses), topic=topic, contract=contract)


class TestDecisionEngine(Base):
    def test_concentrated_failures_trigger_question_and_clause(self):
        observations = []
        for i in range(4):
            observations.append(obs(f'q{i}', 12000 + i * 100, True,
                                   question='布面色差', contract='colour',
                                   clauses=('colour-rush',)))
        for i in range(3):
            observations.append(obs(f'ok{i}', 12100 + i * 100, False,
                                   question='织物验收', clauses=('fabric-main',)))
        plan = evaluate(observations, TighteningRules(), at=13000, epoch=1)
        self.assertEqual(plan['status'], 'TIGHTENING_ACTIVE')
        self.assertEqual([t['key'] for t in plan['questions']], ['布面色差'])
        target = plan['questions'][0]
        self.assertEqual((target['samples'], target['failures']), (4, 4))
        self.assertEqual(target['error_rate'], 1.0)
        self.assertEqual(target['failure_share'], 1.0)
        self.assertEqual([t['key'] for t in plan['clauses']], ['colour-rush'])
        self.assertEqual(plan['coverage']['failures_in_window'], 4)

    def test_sparse_sample_does_not_trigger(self):
        observations = [obs('solo', 12400, True, question='补遗文号', clauses=('note',))]
        plan = evaluate(observations, TighteningRules(), at=13000)
        self.assertEqual(plan['questions'], [])
        self.assertEqual(plan['clauses'], [])
        diagnostic = [t for t in plan['not_triggered'] if t['key'] == '补遗文号'][0]
        self.assertIn('SPARSE_SAMPLE', diagnostic['reasons'])

    def test_old_failures_slide_out_of_window_into_stale(self):
        observations = [obs(f'old{i}', 9900 + i * 200, True,
                            question='旧批次验收', clauses=('old-clause',)) for i in range(3)]
        plan = evaluate(observations, TighteningRules(window_seconds=1800), at=13000)
        self.assertEqual(plan['questions'], [])
        self.assertEqual(plan['clauses'], [])
        stale_q = [t for t in plan['stale'] if t['key'] == '旧批次验收']
        stale_c = [t for t in plan['stale'] if t['key'] == 'old-clause']
        self.assertEqual(len(stale_q), 1)
        self.assertEqual(stale_q[0]['reason'], 'OUTSIDE_STATISTICAL_WINDOW')
        self.assertEqual(stale_q[0]['outside_failures'], 3)
        self.assertEqual(len(stale_c), 1)
        self.assertEqual(plan['coverage']['observations_in_window'], 0)
        self.assertEqual(plan['coverage']['observations_outside_window'], 3)

    def test_spread_failures_fail_concentration_share(self):
        observations = []
        for question in ('q-a', 'q-b', 'q-c'):
            for i in range(3):
                observations.append(obs(f'{question}{i}', 12000 + i * 50, True,
                                       question=question, clauses=(f'clause-{question}',)))
        plan = evaluate(observations, TighteningRules(), at=13000)
        self.assertEqual(plan['questions'], [])
        self.assertTrue(all('LOW_FAILURE_SHARE' in t['reasons'] for t in plan['not_triggered']
                            if t['target_type'] == 'question'))

    def test_window_boundary_is_half_open(self):
        # 恰好落在 at 的观测不属于 [start, at)；start 边界包含。
        rules = TighteningRules(window_seconds=1000, min_samples=2, min_failures=2,
                                min_error_rate=0.5, min_failure_share=0.5)
        observations = [obs('edge-start', 12000, True, question='q', clauses=('c',)),
                        obs('edge-end', 13000, True, question='q', clauses=('c',))]
        plan = evaluate(observations, rules, at=13000)
        self.assertEqual(plan['window_start'], 12000)
        self.assertEqual(plan['coverage']['observations_in_window'], 1)
        self.assertEqual(plan['questions'], [])  # 窗内只有 1 条，样本稀疏

    def test_rules_parse_reject_bad_thresholds(self):
        with self.assertRaises(Exception):
            TighteningRules.parse({'min_samples': 0})
        with self.assertRaises(Exception):
            TighteningRules.parse({'min_error_rate': 1.5})
        rules = TighteningRules.parse({'window_seconds': 300, 'reliable_min_terms': 3})
        self.assertEqual(rules.window_seconds, 300)
        self.assertEqual(rules.reliable_min_terms, 3)

    def test_adapt_event_uses_attribution_and_citations(self):
        row = {
            'run': 'r1', 'feedback_at': 12300, 'failed': 1, 'lane': 'standard',
            'content': {
                'attribution': {'question': '布面色差', 'topic': None, 'contract': 'colour',
                               'query': '对色容差', 'follow_up': ''},
                'citations': [{'document': 'colour-rush'}, {'document': 'colour-rush'},
                               {'document': 'colour-main'}],
                'items': [{'key': 'should-not-fallback'}],
            },
        }
        event = adapt_event(row)
        self.assertEqual(event.question, '布面色差')
        self.assertEqual(event.contract, 'colour')
        self.assertEqual(event.clauses, ('colour-rush', 'colour-main'))
        self.assertEqual(event.raw_query, '对色容差')
        fallback = adapt_event({'feedback_at': 1, 'failed': False,
                                'content': {'items': [{'key': 'k1'}]}})
        self.assertEqual(fallback.clauses, ('k1',))
        self.assertIsNone(fallback.question)


class TestInlineFeedbackBatch(Base):
    def test_inline_events_batch_drives_decision_without_journal(self):
        events = [
            {'run': f'e{i}', 'observed_at': 12000 + i * 100, 'failed': True,
             'question': '色差追问', 'contract': 'colour', 'clauses': ['bad-clause']}
            for i in range(4)
        ]
        plan = self.desk.tighten({'at': 13000, 'events': events})
        self.assertEqual(plan['source'], 'inline')
        self.assertEqual([t['key'] for t in plan['questions']], ['色差追问'])
        self.assertEqual([t['key'] for t in plan['clauses']], ['bad-clause'])
        self.assertIsNotNone(self.desk.tightening.plan_for(0))

    def test_inline_events_accept_journal_shaped_rows(self):
        from tenderloom.tightening import observation_from_dict
        event = observation_from_dict({
            'run': 'r', 'feedback_at': 12300, 'failed': True, 'lane': 'standard',
            'content': json.dumps({'attribution': {'question': 'q1'},
                                   'citations': [{'document': 'c1'}]}),
        })
        self.assertEqual(event.question, 'q1')
        self.assertEqual(event.clauses, ('c1',))


class TestStorePersistence(Base):
    def test_plan_survives_reopen_and_can_release(self):
        store = TighteningStore(self.home / 'tightening.json')
        plan = {'epoch': 1, 'status': 'TIGHTENING_ACTIVE',
                'questions': [{'key': 'q'}], 'clauses': [], 'rules': TighteningRules().as_dict()}
        store.save(plan)
        reopened = TighteningStore(self.home / 'tightening.json')
        self.assertEqual(reopened.get(1)['questions'], [{'key': 'q'}])
        self.assertTrue(reopened.release(1)['released'])
        self.assertIsNone(reopened.get(1))
        self.assertFalse(reopened.release(1)['released'])


class TestSupportGateSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        self.row = record(SAMPLE)

    def _hit(self, match, terms, begin=0, end=12, key='weak-clause', relevance=0.5):
        return Candidate(key, self.row | {'key': key}, relevance,
                         ({'type': 'passage', 'begin': begin, 'end': end,
                           'match': match, 'matched_terms': terms},))

    def _gate(self):
        return SupportGate(active=True, scope={'question': '对色容差'},
                           question_targets=({'key': '对色容差', 'match_scopes': ['colour']},),
                           min_passage=0.3, min_terms=2)

    def test_weak_passage_on_targeted_question_yields_no_citation(self):
        out = choose_with_metrics(self.snapshot, self.request, Cohort(),
                                 [self._hit(0.19, 0)], gate=self._gate())
        self.assertEqual(out['status'], 'no_match')
        self.assertEqual(out['citations'], [])
        self.assertEqual(out['answer'], '')
        self.assertEqual(out['omitted_support'].get('TIGHTENED_SUPPORT'), 1)
        self.assertEqual(out['tightening']['rejected_passages'], 1)
        self.assertEqual(out['tightening']['question_targets'], ['对色容差'])

    def test_strong_passage_still_cited_under_targeted_question(self):
        out = choose_with_metrics(self.snapshot, self.request, Cohort(),
                                 [self._hit(0.67, 3)], gate=self._gate())
        self.assertEqual(out['status'], 'ready')
        self.assertEqual(len(out['citations']), 1)
        self.assertEqual(out['citations'][0]['quote'], self.row['body'][0:12])
        self.assertEqual(out['tightening']['rejected_passages'], 0)
        self.assertEqual(out['omitted_support'], {})

    def test_inactive_gate_keeps_loose_behavior_and_reports(self):
        out = choose_with_metrics(self.snapshot, self.request, Cohort(),
                                 [self._hit(0.19, 0)],
                                 gate=SupportGate.inactive({'question': 'x'}))
        self.assertEqual(out['status'], 'ready')
        self.assertEqual(len(out['citations']), 1)
        self.assertFalse(out['tightening']['active'])

    def test_gate_matches_topic_scope_and_ignores_unrelated_topic(self):
        controller = TighteningController(self.home / 'tightening.json', self.desk.receipts)
        plan = {'questions': [{'key': '布面色差', 'match_scopes': ['colour']}],
                'clauses': [], 'rules': TighteningRules().as_dict()}
        topic_request = Request(query='某个色差追问', at=12000, facets={'topic': 'colour'})
        gate = controller.gate_for(self.snapshot, topic_request, plan=plan, candidates=())
        self.assertTrue(gate.active)
        self.assertEqual(gate.question_targets[0]['key'], '布面色差')
        self.assertFalse(gate.allows({'match': 0.19, 'matched_terms': 0}, 'c'))
        self.assertTrue(gate.allows({'match': 0.9, 'matched_terms': 4}, 'c'))

        other_request = Request(query='某个物流追问', at=12000, facets={'topic': 'delivery'})
        other_gate = controller.gate_for(self.snapshot, other_request, plan=plan, candidates=())
        self.assertFalse(other_gate.active)
        self.assertTrue(other_gate.allows({'match': 0.0, 'matched_terms': 0}, 'c'))

    def test_scope_uses_alias_canonicalization(self):
        scope = scope_for(self.snapshot, self.request, ())
        self.assertEqual(scope['question'], '布面色差')
        self.assertIsNone(scope['topic'])

    def test_quarantine_removes_only_named_clauses(self):
        controller = TighteningController(self.home / 'tightening.json', self.desk.receipts)
        plan = {'clauses': [{'key': 'bad'}], 'questions': []}
        candidates = [Candidate('bad', {'key': 'bad'}, 1.0),
                      Candidate('good', {'key': 'good'}, 1.0)]
        kept, counts, removed = controller.quarantine(candidates, plan, {})
        self.assertEqual([c.key for c in kept], ['good'])
        self.assertEqual(removed, ['bad'])
        self.assertEqual(counts, {'TIGHTENED_CLAUSE_QUARANTINE': 1})


class TestShiftReplayEndToEnd(Base):
    """用 feedback_shift 样本数据跑完整的“反馈→决定→新请求→重试”闭环。"""

    RUNS = [
        ('t-q1-1', '对色容差', 12000, 12300, True),
        ('t-q1-2', '对色容差', 12100, 12400, True),
        ('t-q1-3', '对色容差', 12200, 12500, True),
        ('t-q1-4', '对色容差', 12300, 12600, True),
        ('t-q2-1', '织物验收', 12050, 12300, False),
        ('t-q2-2', '织物验收', 12150, 12400, False),
        ('t-q2-3', '织物验收', 12250, 12500, False),
        ('t-q3-1', '补遗文号', 12400, 12600, True),
        ('t-old-1', '旧批次验收', 9800, 9900, True),
        ('t-old-2', '旧批次验收', 9900, 10000, True),
        ('t-old-3', '旧批次验收', 10000, 10100, True),
    ]
    PAYLOAD = {'at': 13000, 'window_seconds': 1800, 'operator': 'pytest'}

    def _record_shift(self):
        self.desk.catalog.promote(SHIFT_REGISTER)
        self.epoch = self.desk.status()['epoch']
        self.originals = {}
        for rid, query, at, outcome_at, failed in self.RUNS:
            request = {'query': query, 'actor': 'desk', 'at': at, 'limit': 4, 'request_id': rid}
            answer = self.desk.find(request)
            self.originals[rid] = (request, answer)
            self.desk.receipts.record_outcome({
                'event': f'pytest-feedback-{rid}', 'run': rid, 'epoch': self.epoch,
                'at': outcome_at, 'failed': failed})

    def test_decision_targets_and_enforcement(self):
        self._record_shift()
        plan = self.desk.tighten(self.PAYLOAD)
        self.assertEqual([t['key'] for t in plan['questions']], ['布面色差'])
        self.assertEqual([t['key'] for t in plan['clauses']], ['colour-rush'])
        self.assertTrue(any(t['key'] == '补遗文号' and 'SPARSE_SAMPLE' in t['reasons']
                            for t in plan['not_triggered']))
        self.assertTrue(any(t['key'] == '旧批次验收' for t in plan['stale']))

        after_q1 = self.desk.find({'query': '对色容差', 'at': 12900, 'limit': 4,
                                   'request_id': 't-q1-after'})
        self.assertEqual(after_q1['status'], 'no_match')
        self.assertEqual(after_q1['citations'], [])
        self.assertEqual(after_q1['tightening']['question_targets'], ['布面色差'])
        self.assertEqual(after_q1['tightening_quarantine'], ['colour-rush'])
        self.assertEqual(after_q1['filtered']['TIGHTENED_CLAUSE_QUARANTINE'], 1)

        after_q2 = self.desk.find({'query': '织物验收', 'at': 12900, 'limit': 4,
                                   'request_id': 't-q2-after'})
        self.assertEqual(after_q2['status'], 'ready')
        self.assertTrue(any(c['document'] == 'fabric-main' for c in after_q2['citations']))
        self.assertFalse(after_q2['tightening']['active'])

        after_q3 = self.desk.find({'query': '补遗文号', 'at': 12900, 'limit': 4,
                                   'request_id': 't-q3-after'})
        self.assertEqual(after_q3['status'], 'ready')
        self.assertTrue(any(c['document'] == 'addendum-number' for c in after_q3['citations']))

        # 同一请求号重试：沿用收紧前原答，不新增回执。
        retry_request, original = self.originals['t-q1-1']
        self.assertEqual(self.desk.find(dict(retry_request)), original)
        summary = self.desk.receipts.summary(self.epoch)
        self.assertEqual(summary['requests'], len(self.RUNS) + 3)

        # 重启后决定仍在，新请求继续按当前状态求值。
        restarted = self.restart()
        self.assertEqual(restarted.tightening_status(self.epoch)['plan']['questions'][0]['key'],
                         '布面色差')
        restarted_q1 = restarted.find({'query': '对色容差', 'at': 12950, 'limit': 4,
                                        'request_id': 't-q1-after-restart'})
        self.assertEqual(restarted_q1['status'], 'no_match')
        self.assertEqual(restarted_q1['tightening_quarantine'], ['colour-rush'])

    def test_outcome_repost_is_idempotent(self):
        self._record_shift()
        # _record_shift 已用同一 event 名登记过 t-q1-1 的失败；原样重发是幂等重试。
        payload = {'event': 'pytest-feedback-t-q1-1', 'run': 't-q1-1', 'epoch': self.epoch,
                   'at': 12300, 'failed': True}
        first = self.desk.receipts.record_outcome(payload)
        second = self.desk.receipts.record_outcome(payload)
        self.assertTrue(first['duplicate'])
        self.assertTrue(second['duplicate'])
        conflicting = dict(payload, failed=False)
        from tenderloom.model import Conflict
        with self.assertRaisesRegex(Conflict, 'OUTCOME_ALREADY_RECORDED'):
            self.desk.receipts.record_outcome(conflicting)

    def test_cli_tighten_and_http_routes(self):
        self._record_shift()
        payload_file = self.home / 'tighten-payload.json'
        payload_file.write_text(json.dumps(self.PAYLOAD), encoding='utf-8')
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'src'))
        cli = subprocess.run(
            [sys.executable, '-m', 'tenderloom', '--state', str(self.home),
             'tighten', str(payload_file)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        plan = json.loads(cli.stdout)
        self.assertEqual([t['key'] for t in plan['questions']], ['布面色差'])

        status_file = self.home / 'status-payload.json'
        status_file.write_text(json.dumps({'action': 'status'}), encoding='utf-8')
        cli_status = subprocess.run(
            [sys.executable, '-m', 'tenderloom', '--state', str(self.home),
             'tighten', str(status_file)],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(cli_status.returncode, 0, cli_status.stderr)
        self.assertEqual(json.loads(cli_status.stdout)['plan']['status'],
                         'TIGHTENING_ACTIVE')

        with Server(('127.0.0.1', 0), self.home) as server:
            runner = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            runner.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                with urlopen(base + '/tightening', timeout=5) as response:
                    got = json.load(response)
                self.assertEqual(got['plan']['questions'][0]['key'], '布面色差')
                req = UrlRequest(base + '/tightening',
                                 data=json.dumps({'action': 'status'}).encode(),
                                 headers={'Content-Type': 'application/json'}, method='POST')
                with urlopen(req, timeout=5) as response:
                    posted = json.load(response)
                self.assertEqual(posted['plan']['clauses'][0]['key'], 'colour-rush')
                routes = json.load(urlopen(base + '/routes', timeout=5))
                self.assertIn('/tightening', routes['POST'])
                self.assertIn('/tightening', routes['GET'])
            finally:
                server.shutdown()
                runner.join(timeout=3)

    def test_replay_script_completes_ok(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'feedback_shift.py'),
             '--state', str(self.home)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PYTHONPATH=str(ROOT / 'src')))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('REPLAY_OK', result.stdout)
