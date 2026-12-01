from dataclasses import replace
from math import isfinite
from labclause.domain import InputError, ManualRevision
from labclause.clause_windows.service import compare_recall, diagnose, index_identity, retrieve
from tests.runtime_data import CaseData


class TestCandidate(CaseData):
    def test_empty_corpus_remains_defined(self):  # TRAP-43
        result = retrieve(self.query,self.source,[],self.frame)
        diagnostic = compare_recall(self.query,result)
        self.assertEqual(result,())
        self.assertEqual(diagnostic['recall_count'],0)
        self.assertEqual(diagnostic['term_coverage']['coverage'],0.0)

    def test_scores_are_finite_and_order_is_stable(self):
        reversed_order = retrieve(self.query,self.source,reversed(self.admitted),self.frame)
        self.assertEqual(self.offers,reversed_order)
        self.assertTrue(all(isfinite(hit.score) and hit.score > 0 for hit in self.offers))

    def test_inaccessible_entries_are_not_in_search_statistics(self):
        restricted = diagnose(self.query,self.source,[],self.frame)
        permitted = diagnose(self.query,self.source,self.admitted,self.frame)
        self.assertLess(restricted['searchable_records'],permitted['searchable_records'])
        self.assertNotEqual(index_identity(self.source,[]),index_identity(self.source,self.admitted))

    def test_revision_mismatch_fails_fast(self):
        changed = replace(self.source,manual_release=ManualRevision(4,4,'foreign-release'))
        with self.assertRaisesRegex(InputError,'different release'):
            retrieve(self.query,changed,self.admitted,self.frame)

    def test_primary_candidate_has_explainable_recall(self):
        by_key = {result.record.key:result for result in self.offers}
        hit = by_key[self.demo['expected']['first']]
        self.assertTrue(hit.recall_channels)
        self.assertTrue(hit.excerpt_proof)
        self.assertGreater(compare_recall(self.query,self.offers)['term_coverage']['distinct_routes'],0)

    def test_large_candidate_limit_is_rejected(self):
        bad = self.with_state(config={'retrieval':{'budget':200}})
        with self.assertRaisesRegex(InputError,'recall budget'):
            retrieve(self.query,self.source,self.admitted,bad)
