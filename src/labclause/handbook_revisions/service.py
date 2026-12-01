from collections import Counter
from ..domain import InputError, VisibleProcedures, is_visible, object_value, rows
from .contracts import patch_options
from .selection import choose_source, merge_state, release_readiness, verify_delta_timing


PATCH_FIELDS = frozenset(('records','changes','config','rules','holds','signals','exposures','campaigns'))


def assemble(current, change, effective=None):
    proposed = object_value(change,'submitted release')
    unknown = set(proposed).difference(PATCH_FIELDS)
    if unknown or not proposed:
        raise InputError('publication cannot use unknown fields or be empty')
    dropped = []
    if effective is not None and 'changes' in proposed:
        stream = rows(proposed['changes'],'version event stream')
        events, dropped = verify_delta_timing(effective,stream)
        proposed = dict(proposed,changes=events)
    state, rejected = merge_state(current,proposed)
    state.update(patch_options(current,proposed))
    state['issues'] = [*dropped,*rejected]
    return state


def resolve(frame, query):
    candidate_records, reading = choose_source(frame,query)
    eligible = []
    for entry in candidate_records:
        if is_visible(entry,query.actor):
            eligible.append(entry)
    return VisibleProcedures(frame.manual_release,tuple(eligible),reading,tuple(frame.data.get('issues',[])))


def inventory(frame, query):
    descriptors = release_readiness(frame,query.at)
    snapshot = resolve(frame,query)
    return dict(generation=snapshot.manual_release.generation,eligible_records=len(snapshot.records),
                quarantined=len(snapshot.revision_warnings),details=descriptors)


def quarantine_summary(frame):
    breakages = Counter(part.rpartition(':')[2].strip() for part in frame.data.get('issues',[]))
    return dict(total=breakages.total(),reasons=dict(breakages))
