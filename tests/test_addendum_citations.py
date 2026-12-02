from dataclasses import replace

from tenderloom.notice_freshness.contracts import Cohort
from tenderloom.addendum_citations.service import choose_with_metrics
from tenderloom.model import Candidate, Request, record
from tests.fixture import Base, QUERY, SAMPLE


class TestSelection(Base):
    def setUp(self):
        super().setUp()
        self.publish()
        self.snapshot = self.desk.catalog.read()
        self.request = Request.parse(QUERY)
        row = record(SAMPLE)
        self.hit = Candidate(row['key'], row, 1.0, ({'type':'passage','begin':0,'end':len(row['body']),'match':1.0},))

    def select(self, hits, request=None, state=None):
        return choose_with_metrics(state or self.snapshot, request or self.request, Cohort(), hits)

    def test_empty_pool_has_zero_coverage_without_division(self):
        result = self.select([])
        self.assertEqual(result['status'], 'no_match')
        self.assertIsNone(result['selection_metrics']['mean_score'])
        self.assertEqual(result['selection_metrics']['eligible'], 0)

    def test_zero_feature_never_escapes_selection(self):
        response = self.select([replace(self.hit, signal=0.0)])
        self.assertEqual(response['items'], [])
        self.assertEqual(response['below_floor'], 1)

    def test_selection_reports_actual_rows(self):
        out = self.select([self.hit])
        self.assertEqual([item['key'] for item in out['items']], ['first'])
        self.assertEqual(out['selection_metrics']['shown'], 1)
        self.assertEqual(out['selection_metrics']['mean_score'], 1.0)

    def test_selected_rows_do_not_expose_private_attributes(self):
        row = self.hit.row | {'attributes': {'internal_reference':'HIDDEN_TOKEN', 'entity':'xyz'}}
        clean = self.select([replace(self.hit, row=row)])
        self.assertNotIn('HIDDEN_TOKEN', repr(clean))
        self.assertNotIn('attributes', clean['items'][0])

    def test_quotes_are_budgeted_and_deduplicated(self):
        second = replace(self.hit,key='another',row=self.hit.row | {'key':'another'})
        result = self.select([second, self.hit])
        self.assertEqual(len(result['citations']),1)
        declared = result['citations'][0]
        self.assertEqual(declared['quote'], self.hit.row['body'][declared['start']:declared['end']])
        self.assertEqual(declared['version'], self.snapshot.version)

    def test_bad_offsets_never_return_contents(self):
        wrong = replace(self.hit,evidence=({'type':'passage','begin':-4,'end':12,'match':.98},))
        result = self.select([wrong])
        self.assertEqual(result['decision'],'NO_VISIBLE_SUPPORT')
        self.assertEqual(result['answer'],'')

    def test_live_handoff_invalidates_prior_quote(self):
        from tenderloom.model import Missing
        citation = self.select([self.hit])['citations'][0]
        self.assertEqual(self.desk.citation(QUERY | citation)['quote'], citation['quote'])
        self.hold(1)
        with self.assertRaisesRegex(Missing, 'NO_CURRENT_CITATION'):
            self.desk.citation(QUERY | citation)
