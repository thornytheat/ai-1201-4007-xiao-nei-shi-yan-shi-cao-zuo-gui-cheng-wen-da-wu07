from collections import defaultdict
from dataclasses import replace
from ..domain import InputError, fingerprint, integer
from .contracts import ordered
from .ranking_signals import inspect_recall, search


def _expect_version(source, frame):
    if frame.manual_release != source.manual_release:
        raise InputError('admitted catalogue came from a different release')
    raw = frame.data.get('config',{}).get('retrieval',{})
    if not isinstance(raw,dict):
        raise InputError('candidate policy must be an object')
    return raw


def retrieve(query, source, allowed, frame):
    policy = _expect_version(source,frame)
    portion = integer(policy.get('budget',40),'recall budget',1,150)
    permitted = replace(source,records=tuple(allowed))
    ranked = ordered(search(query,permitted,policy))
    previous = set()
    output = []
    for option in ranked:
        identifier = option.record.key
        if identifier in previous:
            raise InputError('candidate occurred twice')
        previous.add(identifier)
        if len(output) < portion:
            output.append(option)
    return tuple(output)


def _recall_report(query, source, allowed, frame):
    policy = _expect_version(source,frame)
    subset = tuple(allowed)
    reference_notes = inspect_recall(query,replace(source,records=subset),policy)
    reference_notes.update({'searchable_records':len(subset),'generation':source.manual_release.generation})
    return reference_notes


def index_identity(source, allowed):
    generation = source.manual_release.generation
    included = tuple(sorted((card.key,card.updated) for card in allowed))
    state = generation,source.manual_release.digest,included
    return fingerprint(state)


def compare_recall(query, offers):
    candidates_by_route = defaultdict(int)
    remaining = set(query.procedure_terms)
    initial_terms = len(remaining)
    for candidate in offers:
        remaining.difference_update(candidate.excerpt_proof.get('matched',()))
        for key in candidate.recall_channels:
            candidates_by_route[key] += 1
    support = initial_terms - len(remaining)
    return {'recall_count':len(offers),'channel_counts':dict(candidates_by_route),
            'term_coverage':{'total_terms':initial_terms,'covered_terms':support,
                             'unmatched':sorted(remaining),'distinct_routes':len(candidates_by_route),
                             'coverage':support/initial_terms if initial_terms else 0}}


from .ranking_signals import inspection_depth
from dataclasses import replace


def diagnose(query, source, allowed, frame):
    visible = tuple(allowed)
    trace = _recall_report(query,source,visible,frame)
    return {**trace, "coverage_profile":inspection_depth(replace(source,records=visible),query)}
