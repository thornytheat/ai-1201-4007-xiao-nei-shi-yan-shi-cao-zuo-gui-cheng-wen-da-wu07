from dataclasses import replace
from ..domain import InputError, make_query, tokens
from .contracts import QueryBudget, operating_context
from .interpretation import diagnostics, interpret


def prepare(raw, actor, frame, now, hint=''):
    original = make_query(raw,actor,now,context_transform=operating_context)
    expansion, profile = interpret(original,frame,hint)
    offsets = tuple((part.start,part.end) for part in tokens(original.text))
    limits = QueryBudget.for_search(frame)
    limits.enforce(original,expansion,len(offsets))
    return replace(original,question_scope={**profile,'_source_spans':[list(offset) for offset in offsets]},
                   procedure_terms=expansion.words,reference_notes=expansion.reference_notes)


def inspect(raw, actor, frame, now):
    packet = prepare(raw,actor,frame,now)
    detail = diagnostics(packet,frame)
    return dict({'notes':packet.reference_notes},search_terms=packet.procedure_terms,source_spans=packet.question_scope['_source_spans'],
                requested_at=packet.at,edition_digest=frame.manual_release.digest,interpretation=detail)


def preflight(raw, actor, frame, now, hint=''):
    normalized = prepare(raw,actor,frame,now,hint)
    constraints = diagnostics(normalized,frame)
    if constraints.get('fits_question_budget') is False:
        raise InputError('too many topic groups')
    return normalized
