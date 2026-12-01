from collections import defaultdict
from ..domain import InputError, fingerprint
from .contracts import Instruction
from .outcome import checks_for, issue, ops_check


def finalize_decision(query, decision, source, frame, explanations, denials, cause='', ordering_evidence=None):
    if source.manual_release != frame.manual_release:
        raise InputError('handoff state selected a different release')
    if type(decision) is not Instruction:
        raise InputError('issue a structured handoff')
    point = frame.manual_release
    operational = {'status':decision.status,'items':decision.items,'checks':decision.checks,'details':decision.details}
    audit_source = {'cursor':point.cursor,'generation':point.generation,'edition_digest':point.digest,
                    'notes':query.reference_notes, 'exclusions':denials,'retrieval':explanations,
                    'ordering':ordering_evidence}
    reason = cause or (decision.checks[0] if decision.checks else '')
    operational.update(audit_source, reason=reason, source_quarantine_count=len(source.revision_warnings))
    operational.update(operational_checks=checks_for(decision),shift_readiness=ops_check(query.question_scope,decision.items))
    return operational,decision.anchor


def finalize(query, ordering, source, frame, explanations, denials):
    decision = issue(query,ordering)
    return finalize_decision(query, decision, source, frame, explanations, denials,
                             cause=ordering.cause, ordering_evidence=ordering.answer_evidence)


def receipt_identity(raw, query, manual_release):
    scope = fingerprint(sorted(query.actor.roles))
    return fingerprint((query.actor.key,scope,query.actor.operator,query.at,manual_release.cursor,fingerprint(raw)))


def audit_receipt(payload):
    manual = payload['status']=='manual-review'
    reference = [item['id'] for item in payload['items']]
    invalid = bool(set(reference)) == manual or len(reference) != len(set(reference))
    if invalid:
        raise InputError('handoff validity mismatch')
    rejected = dict(payload['exclusions'])
    rejected.pop('invalid-restriction',None)
    return {'manual':manual,'unique_references':len(reference),'record_reasons':sum(rejected.values()),
            'generation_proven':bool(payload['edition_digest']),'operation_metrics':len(payload['operational_checks'])}


def replay_summary(replies):
    groups = defaultdict(int)
    publications = defaultdict(int)
    count_items = count_manual = ruled_out = 0
    for answer in replies:
        excerpt_proof = audit_receipt(answer)
        count_items += excerpt_proof['unique_references']
        count_manual += excerpt_proof['manual']
        ruled_out += excerpt_proof['record_reasons']
        groups[answer['status']] += 1
        publications[str(answer['cursor'])] += 1
    evaluated = len(replies)
    return {'accepted':evaluated,'selected_rows':count_items,'manual_decisions':count_manual,'excluded_rows':ruled_out,
            'items_per_decision':count_items/evaluated if evaluated else 0,'decision_counts':dict(groups),
            'cursor_counts':dict(publications)}


def seal_receipt(payload, request_id):
    audit = audit_receipt(payload)
    return {**payload,'receipt':request_id,'audit':audit,
            'audit_state':{'is_operational':not audit['manual'],'checked_reasons':audit['record_reasons'],
                           'has_operational_evidence':audit['operation_metrics']>0}}


def operator_copy(receipt):
    keep = {'status','cursor','generation','receipt','edition_digest','audit','checks'}
    return {key:val for key,val in receipt.items() if key in keep}
