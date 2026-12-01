from dataclasses import replace
from labclause.domain import InputError
from labclause.handbook_revisions.service import assemble, inventory, quarantine_summary, resolve
from tests.runtime_data import CaseData


class TestEdition(CaseData):
    def test_future_record_is_absent_at_query_time(self):  # TRAP-42
        before = resolve(self.frame,self.query)
        after = resolve(self.frame,replace(self.query,at=self.query.at+60))
        self.assertNotIn('scheduled-replacement',{x.key for x in before.records})
        self.assertIn('scheduled-replacement',{x.key for x in after.records})

    def test_stale_publication_is_rejected(self):  # TRAP-26
        self.desk.publish(self.demo['incident'])
        with self.assertRaisesRegex(InputError,'expected cursor 1, current 2'):
            self.desk.publish(self.demo['incident'])
        self.assertEqual(self.desk.store.status()['cursor'],2)

    def test_version_replay_restores_old_index(self):  # TRAP-54
        normal = self.desk.decide(self.request,self.actor)
        revision = self.desk.publish(self.demo['incident'])
        updated = self.desk.decide(self.request,self.actor)
        self.assertNotEqual(updated['retrieval']['index_digest'],normal['retrieval']['index_digest'])
        self.assertNotEqual(updated['receipt'],normal['receipt'])
        self.desk.rollback({'expected_cursor':revision['cursor'],'effective':self.query.at,'generation':1})
        restored = self.desk.decide(self.request,self.actor)
        self.assertEqual(restored['retrieval']['index_digest'],normal['retrieval']['index_digest'])
        self.assertNotEqual(restored['receipt'],normal['receipt'])

    def test_invalid_base_card_is_quarantined(self):
        summary = quarantine_summary(self.frame)
        self.assertEqual(summary['total'],1)
        self.assertEqual(summary['reasons'],{'record id and label required':1})
        self.assertNotIn('invalid-record',{x.key for x in self.source.records})

    def test_changes_beyond_activation_do_not_remove_data(self):
        chosen = self.demo['expected']['first']
        alteration = {'changes':[{'id':chosen,'at':self.query.at+3,'action':'withdraw'}]}
        amended = assemble(self.frame.data,alteration,self.query.at-2)
        proposed = self.with_state(**amended)
        eligible = {item.key for item in resolve(proposed,self.query).records}
        self.assertIn(chosen,eligible)
        self.assertEqual(len(amended['issues']),1)

    def test_inventory_counts_only_reader_visible_objects(self):
        overview = inventory(self.frame,self.query)
        self.assertEqual(overview['eligible_records'],len(self.source.records))
        self.assertEqual(overview['quarantined'],1)
        self.assertEqual(overview['generation'],1)
