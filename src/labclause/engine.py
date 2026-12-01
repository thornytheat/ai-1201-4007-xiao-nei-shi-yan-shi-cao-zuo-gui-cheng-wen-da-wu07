from pathlib import Path
import json
import time

from .domain import BenchReader, InputError, RevisionConflict, fingerprint, integer, object_value, rows, wording
from .ledger import ProcedureHistory
from .lab_followup import service as intake
from .handbook_revisions import service as sources
from .clause_windows import service as recall
from .bench_roles import service as gate
from .answer_sources import service as order
from .cited_response import service as dispatch
from .cited_response.contracts import Instruction
from .handover import adjudication as handover_adjudication
from .handover import service as handover_service
from .handover.contracts import idempotency_key_of, handover_at_of
from .handover.conflicts import (
    CONFLICT_REASON, REVOCATION_REASON, conflict_for_sections,
    citation_revocation_blocks,
)


class BenchDesk:
    def __init__(self, storage, clock=None):
        self.store = ProcedureHistory(storage)
        self.clock = clock or (lambda: int(time.time()))

    def publish(self, envelope):
        """发布一个规程信封；带幂等键时原样重试返回首次回执且不新增游标。"""
        receipt, _replayed = self.publish_ex(envelope)
        return receipt

    def publish_ex(self, envelope):
        submitted = object_value(envelope, 'publication')
        key = idempotency_key_of(submitted)
        request_fingerprint = fingerprint(submitted)
        if key:
            cached = self.store.get_batch_receipt(key)
            if cached is not None:
                if cached['request_fingerprint'] != request_fingerprint:
                    raise InputError('idempotency key was reused with a different batch')
                return cached['receipt'], True
        receipt = self._publish_once(submitted)
        if key:
            self.store.save_batch_receipt(key, request_fingerprint, receipt['cursor'],
                                          receipt, submitted, receipt.get('adjudicated_at', self.clock()))
        return receipt, False

    def publication_reply(self, envelope):
        receipt, replayed = self.publish_ex(envelope)
        return (200 if replayed else 201), receipt

    def _publish_once(self, submitted):
        at = integer(submitted.get('effective', self.clock()), 'effective')
        expected = integer(submitted.get('expected_cursor'), 'expected_cursor')
        changes = object_value(submitted.get('patch'), 'patch')
        frame = self.store.publish(expected, at, lambda state: sources.assemble(state, changes, at))
        receipt = {'cursor':frame.manual_release.cursor,'generation':frame.manual_release.generation,
                   'digest':frame.manual_release.digest,
                   'quarantined':sources.quarantine_summary(frame)}
        # 批次裁定随回执产出：按交班时刻逐条给出生效结论与跨规程冲突。
        adjud_at = handover_at_of(submitted, at)
        report = handover_adjudication.adjudicate_batch(submitted, frame, adjud_at)
        receipt['batch'] = report
        receipt['adjudicated_at'] = adjud_at
        receipt['decision_summary'] = handover_service.handover_decision_summary(report)
        return receipt

    def seed(self, fixture):
        if not self.store.status()['cursor']:
            initial = {'expected_cursor':0,'effective':fixture['effective'],'patch':fixture['initial']}
            try:
                self.publish(initial)
            except RevisionConflict:
                if not self.store.status()['cursor']:
                    raise
        return self.store.status()

    def rollback(self, envelope):
        request = object_value(envelope, 'rollback')
        frame = self.store.rollback(request.get('expected_cursor'),request.get('effective',self.clock()),
                                    request.get('generation'))
        return {'cursor':frame.manual_release.cursor,'digest':frame.manual_release.digest,'generation':frame.manual_release.generation}

    def _read(self, raw, actor):
        envelope = object_value(raw, 'request')
        now = self.clock()
        at = integer(envelope.get('at', now), 'as-of time')
        if not actor.operator and at != now:
            raise InputError('only operators can replay a historical or future view')
        frame, head = self.store.frame(at)
        visibility = fingerprint((actor.key, sorted(actor.roles), actor.operator))
        session = wording(envelope.get('session', ''),'session',80)
        turn = integer(envelope.get('turn',0),'turn')
        anchor = ''
        if frame.manual_release.cursor == head and session and turn:
            anchor = self.store.contextual_hint(actor.key,session,turn,head,visibility)
        query = intake.preflight(envelope,actor,frame,now,anchor)
        entry = sources.resolve(frame,query)
        admitted, denials = gate.filter_records(query,entry,frame)
        offers = recall.retrieve(query,entry,admitted,frame)
        return query, frame, entry, admitted, denials, offers, visibility

    def decide(self, raw, actor):
        query, frame, entry, admitted, denials, offers, visibility = self._read(raw, actor)
        choice = order.rank(query,offers,entry,frame)
        overview = recall.compare_recall(query,offers)
        overview['index_digest'] = recall.index_identity(entry,admitted)
        decision = self._safety_decision(query, choice, frame)
        if decision is not None:
            payload, next_anchor = dispatch.finalize_decision(
                query, decision, entry, frame, overview, denials,
                cause=decision.checks[0], ordering_evidence=choice.answer_evidence)
        else:
            payload, next_anchor = dispatch.finalize(query,choice,entry,frame,overview,denials)
        request_id = dispatch.receipt_identity(raw,query,entry.manual_release)
        receipt = dispatch.seal_receipt(payload,request_id)
        next_turn = (query.session,query.turn,visibility,next_anchor) if query.session else None
        return self.store.record(actor.key,request_id,entry.manual_release,receipt,next_turn)

    def _safety_decision(self, query, choice, frame):
        """现行条文安全裁定：被引用条文间存在手续冲突或命中到期撤销时，不答复可办。"""
        cited_records = [hit.record for hit in choice.cited_sections]
        conflict = conflict_for_sections(cited_records)
        if conflict is not None:
            return Instruction.manual(CONFLICT_REASON, conflict=conflict.to_dict())
        blocked = citation_revocation_blocks(
            frame.data, [record.key for record in cited_records], query.at)
        if blocked:
            return Instruction.manual(REVOCATION_REASON, blocks=blocked)
        return None

    def batch(self, body, actor):
        submitted = rows(body, 'queries', 30)
        if any(not isinstance(row, dict) or row.get('session') for row in submitted):
            raise InputError('batch requires independent query objects')
        # Pin the server clock once for the batch. Every row still computes its own
        # candidate features, permission set and term contributions.
        point = self.clock()
        fixed = BenchDesk.__new__(BenchDesk)
        fixed.store = self.store
        fixed.clock = lambda: point
        replies = [fixed.decide(request, actor) for request in submitted]
        return {'results':replies,'reconciliation':dispatch.replay_summary(replies)}

    def diagnostics(self, raw, actor):
        if not actor.operator:
            raise InputError('diagnostics require operator role')
        query, frame, state, allowed, denials, offers, _ = self._read(raw,actor)
        assigned = order.rank(query,offers,state,frame)
        gate_info = gate.inspect_gate(query,state,frame)
        gate_info['active_withdrawals'] = gate.hold_overview(frame,query.at)
        gate_info['totals'] = gate.exclusion_counts(state,allowed,denials)
        return {'intake':intake.inspect(raw,actor,frame,query.at),'source':sources.inventory(frame,query),
                'gate':gate_info,'recall':recall.diagnose(query,state,allowed,frame),
                'ranking':order.explain_order(offers,assigned,query.limit),
                'released_cursor':frame.manual_release.cursor}

    def handover(self, body, actor):
        """交班核对：裁定批次逐条生效状态，并用同一查询链路对照检索回执。"""
        if isinstance(body, dict) and isinstance(body.get('handover'), dict):
            # 允许直接消费自带批次与交班查询的完整场景档案。
            fixture = body
            req = dict(fixture['handover'])
            req.setdefault('batch', fixture.get('batch'))
        else:
            req = object_value(body, 'handover request')
        at = integer(req.get('at', self.clock()), 'handover at')
        envelope = req.get('batch')
        stored = None
        if not isinstance(envelope, dict):
            key = wording(req.get('batch_id') or req.get('idempotency_key') or '', 'batch id', 128)
            if key:
                stored = self.store.get_batch_receipt(key)
            if stored is None:
                raise InputError('handover requires an inline batch envelope or a known batch_id')
            envelope = stored['envelope']
        frame, head = self.store.frame(at)
        report = handover_adjudication.adjudicate_batch(envelope, frame, at)
        report['cursor_at_handover'] = frame.manual_release.cursor
        report['head_cursor'] = head
        key = idempotency_key_of(envelope)
        if key:
            cached = self.store.get_batch_receipt(key)
            if cached is not None:
                report['receipt'] = {
                    'idempotency_key': key, 'cursor': cached['cursor'],
                    'request_fingerprint': cached['request_fingerprint'],
                    'receipt_cursor_matches_view': cached['cursor'] <= frame.manual_release.cursor}
        queries = rows(req.get('queries', []), 'handover queries', 10)
        search = [handover_service.compact_search_reply(self.decide(qraw, actor)) for qraw in queries]
        report['search'] = search
        report['reconciliation'] = handover_service.reconcile_search(report['verdicts'], search)
        report['decision'] = handover_service.handover_decision_summary(report)
        return report


def fixture_at(source):
    data = json.loads(Path(source).read_text(encoding='utf-8'))
    return object_value(data, 'demonstration data')


def sample_actor(data):
    return BenchReader(data['actor'],frozenset(data['roles']),True)
