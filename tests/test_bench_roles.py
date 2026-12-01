from dataclasses import replace
from labclause.domain import InputError, ManualRevision
from labclause.bench_roles.service import exclusion_counts, filter_records, hold_overview, inspect_gate
from tests.runtime_data import CaseData


class TestGate(CaseData):
    def test_half_open_control_window(self):  # TRAP-23
        hold = {'id':'*','begin':self.query.at,'until':self.query.at+5}
        proposed = self.with_state(holds=[hold])
        excluded, denial = filter_records(self.query,self.source,proposed)
        after, _ = filter_records(replace(self.query,at=self.query.at+5),self.source,proposed)
        self.assertEqual(excluded,())
        self.assertEqual(denial['active-withdrawal'],len(self.source.records))
        self.assertTrue(after)

    def test_overlapping_rules_are_order_independent(self):  # TRAP-19
        first = {'id':'*','begin':10000,'until':15000,'reason':'global hold'}
        next_ = {'id':self.demo['expected']['first'],'begin':11500,'until':15000,'reason':'target hold'}
        normal = filter_records(self.query,self.source,self.with_state(holds=[first,next_]))
        reverse = filter_records(self.query,self.source,self.with_state(holds=[next_,first]))
        self.assertEqual(normal,reverse)
        self.assertEqual(normal[1]['active-withdrawal'],len(self.source.records))

    def test_invalid_restriction_is_flagged_without_blocking_valid_service(self):
        proposed = self.with_state(holds=[{'id':'*','begin':14000,'until':14000}])
        allowed, rejection = filter_records(self.query,self.source,proposed)
        self.assertEqual(allowed,self.admitted)
        self.assertEqual(rejection['invalid-restriction'],1)

    def test_inventory_gate_conserves_records(self):
        tallies = exclusion_counts(self.source,self.admitted,self.denials)
        self.assertEqual(tallies['admitted'] + tallies['excluded'],len(self.source.records))
        self.assertEqual(tallies['diagnostics'],self.denials)

    def test_global_restriction_report_keeps_next_end(self):
        patch = {'id':'*','begin':10000,'until':13400,'reason':'counter closed'}
        health = hold_overview(self.with_state(holds=[patch]),self.query.at)
        self.assertEqual(health['current'],1)
        self.assertEqual(health['next_expiry'],13400)

    def test_diagnostics_retain_admission_numbers(self):
        findings = inspect_gate(self.query,self.source,self.frame)
        self.assertEqual(findings['admitted'],len(self.admitted))
        self.assertIn('limits', findings)
