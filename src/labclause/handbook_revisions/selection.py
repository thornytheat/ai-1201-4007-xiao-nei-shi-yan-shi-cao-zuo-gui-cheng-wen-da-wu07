from collections import defaultdict
from ..domain import InputError, ManualSection, integer, live, rows
from .contracts import Mutation, catalogue


def merge_state(current, patch):
    docs, revision_warnings = catalogue(patch.get('records', current.get('records', [])))
    versions = {(row['id'], row.get('begin', 0)):row for row in docs}
    if len(versions) < len(docs):
        revision_warnings.append('duplicate effective start within an accession')
    denied = dict(current.get('withdrawn', {})) if 'records' not in patch else {}
    for event in rows(patch.get('changes', []), 'edition changes'):
        try:
            change = Mutation.decode(event)
            if change.action == 'withdraw':
                denied[change.key] = max(change.recorded, denied.get(change.key, 0))
            else:
                point = change.raw.get('begin', 0)
                original = versions.get((change.key, point))
                if original and change.recorded <= original.get('updated', point):
                    raise InputError('older record revision')
                versions[(change.key, point)] = change.raw
        except InputError as problem:
            revision_warnings.append(str(problem))
    ledger = sorted(versions.values(), key=lambda row:(row['id'], row.get('begin', 0)))
    return {'records':ledger, 'withdrawn':denied}, revision_warnings


def choose_source(frame, query):
    groups = defaultdict(list)
    for item in frame.data.get('records', []):
        version = ManualSection.parse(item)
        if version.begin <= query.at and version.updated <= query.at:
            groups[version.key].append(version)
    revoked = frame.data.get('withdrawn', {})
    chosen = []
    overlaps = 0
    for key in sorted(groups):
        editions = sorted(groups[key], key=lambda item:(item.begin, item.updated), reverse=True)
        overlaps += sum(live(version, query.at) for version in editions) > 1
        latest = editions[0]
        if not live(latest, query.at):
            continue
        stop = integer(revoked.get(key, 2**52), 'withdrawal')
        if latest.updated <= stop <= query.at:
            continue
        chosen.append(latest)
    return tuple(chosen), {'active_conflicts':overlaps}


def release_readiness(frame, at):
    revisions = defaultdict(list)
    for row in frame.data.get('records', []):
        version = ManualSection.parse(row)
        revisions[version.key].append(version)
    collisions = []
    for key, values in sorted(revisions.items()):
        active = sorted((version for version in values if live(version, at)), key=lambda rec:rec.updated)
        if len(active) > 1:
            collisions.append({'record':key, 'revisions':[rec.updated for rec in active]})
    return {'accessions':len(revisions),'revisions':sum(len(value) for value in revisions.values()),
            'overlaps':collisions,'withdrawals':sorted(frame.data.get('withdrawn', {}))}


def verify_delta_timing(effective, events):
    admitted = []
    rejected = []
    for item in events:
        try:
            event = Mutation.decode(item)
        except InputError as exc:
            rejected.append(str(exc))
            continue
        if event.recorded > effective:
            rejected.append(f'{event.key}: event beyond publication boundary')
        else:
            admitted.append(item)
    return admitted, rejected
