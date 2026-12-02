from dataclasses import asdict, replace
from pathlib import Path

from .model import Candidate, Conflict, ContractError, Missing, Request, integer, mapping
from .addendum_editions.service import Catalog
from .tender_passages.service import compile_index, inspect_query
from .notice_freshness.service import distribution, epoch_horizon, validate as signal_policy
from .disclosure_windows.service import available, eligible_revision, validate as guard_policy
from .addendum_citations.service import choose_with_metrics, validate as selection_policy
from .amendment_chain.service import assess, validate as operation_policy
from .clarification_log.contracts import RunKey, rolling_funnel
from .clarification_log.service import Receipts
from .tightening.service import TighteningController


class Desk:
    def __init__(self, home):
        path = Path(home)
        self.catalog = Catalog(path / 'catalog.sqlite3', self._compile)
        self.receipts = Receipts(path / 'activity.sqlite3')
        self.tightening = TighteningController(path / 'tightening.json', self.receipts)

    @staticmethod
    def _compile(rows, policy, previous, changed):
        signal_policy(policy)
        guard_policy(policy)
        selection_policy(policy)
        operation_policy(policy)
        return compile_index(rows, policy, previous, changed)

    def find(self, payload):
        request = Request.parse(payload)
        for _ in range(3):
            snapshot = self.catalog.read()
            key = RunKey.build(request, snapshot)
            answer = self.receipts.replay(key)
            if answer is None:
                answer = self._decide(snapshot, request, key)
            if self.catalog.read().epoch == snapshot.epoch:
                return answer
        raise Conflict('CATALOG_MOVED_DURING_REQUEST')

    def _decide(self, snapshot, request, key):
        visible, denied = available(snapshot, request)
        eligible_snapshot = replace(snapshot, rows=visible)
        recalled, channels = inspect_query(eligible_snapshot, request)
        window = epoch_horizon(snapshot, request.at)
        observations = self.receipts.observations(snapshot.epoch, window['first_observation'], window['before'])
        cohort, scored, provenance = distribution(snapshot, request, recalled, observations)
        checked, declined = assess(snapshot, request, scored, cohort)
        for reason, count in declined.items():
            denied[reason] = denied.get(reason, 0)+count
        plan = self.tightening.plan_for(snapshot.epoch)
        gate = self.tightening.gate_for(snapshot, request, plan, candidates=checked)
        checked, quarantine_counts, quarantined = self.tightening.quarantine(checked, plan, gate.scope)
        for reason, count in quarantine_counts.items():
            denied[reason] = denied.get(reason, 0) + count
        result = choose_with_metrics(snapshot, request, cohort, checked, gate=gate)
        result.update(filtered=denied, signals=asdict(provenance), recalled=len(recalled), search=channels, route=cohort.lane,
                      route_reason=cohort.reason, experiment=cohort.experiment, bucket=cohort.bucket,
                      digest=snapshot.digest, at=request.at)
        result['observation_window'] = window
        result['attribution'] = {'query': request.query, 'follow_up': request.follow_up, **gate.scope}
        result['tightening_quarantine'] = quarantined
        return self.receipts.save(key, cohort.lane, result)

    def tighten(self, payload):
        payload = mapping(payload, 'tightening request')
        action = payload.get('action', 'decide')
        latest = self.catalog.read()
        epoch = integer(payload['epoch'], 'epoch', 0) if 'epoch' in payload else latest.epoch
        if action == 'release':
            return self.tightening.release(epoch)
        if action == 'status':
            return self.tightening.status(epoch)
        if action != 'decide':
            raise ContractError('TIGHTENING_ACTION_UNKNOWN')
        return self.tightening.review(epoch, payload)

    def tightening_status(self, epoch=None):
        latest = self.catalog.read()
        return self.tightening.status(latest.epoch if epoch is None else epoch)

    def status(self):
        latest = self.catalog.read()
        return {'status': 'ok', 'epoch': latest.epoch, 'version': latest.version, 'digest': latest.digest}

    def activity(self, after=0):
        anchor = self.catalog.read()
        return {'head': self.status(), 'history': self.catalog.history(after),
                'observations': self.receipts.summary(anchor.epoch), 'generation': self.catalog.release_info(anchor.version),
                'tightening': self.tightening.status(anchor.epoch),
                'recent': self.receipts.timeline(anchor.epoch, 0, 20)}

    def funnel(self, request):
        latest = self.catalog.read()
        timestamp = integer(request.get('at'),'report cutoff')
        active = integer(request.get('epoch',latest.epoch),'activation')
        return {'epoch':active,'at':timestamp,'windows':rolling_funnel(self.receipts,active,timestamp)}

    def citation(self, payload):
        from .model import identifier
        query = mapping(payload, 'citation request')
        request = Request.parse({**query, 'query': ''})
        latest = self.catalog.read()
        expected = integer(query.get('version'), 'version', 1)
        if latest.version != expected:
            raise Conflict('CITATION_GENERATION_EXPIRED')
        key = identifier(query.get('document'), 'document')
        row = eligible_revision(latest, request, key, integer(query.get('revision'), 'revision', 1))
        if row is None:
            raise Missing('NO_CURRENT_CITATION')
        checked, _ = assess(latest,request,[Candidate(key,row,1)],None)
        if not checked:
            raise Missing('NO_CURRENT_CITATION')
        begin = integer(query.get('start'), 'start', 0, len(row['body']))
        end = integer(query.get('end'), 'end', begin+1, len(row['body']))
        if self.catalog.read().epoch != latest.epoch:
            raise Conflict('CATALOG_MOVED_DURING_REQUEST')
        return {'document': key, 'revision': row['revision'], 'version': latest.version,
                'quote': row['body'][begin:end]}
