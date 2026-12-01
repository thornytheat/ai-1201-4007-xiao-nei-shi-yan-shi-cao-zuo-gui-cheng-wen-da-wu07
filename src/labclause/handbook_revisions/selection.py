from collections import defaultdict
from types import SimpleNamespace

from ..domain import InputError, ManualSection, integer, live, rows
from ..handover.contracts import approval_view, book_of, procedure_of
from .contracts import Mutation, catalogue


def merge_state(current, patch):
    docs, revision_warnings = catalogue(patch.get('records', current.get('records', [])))
    versions = {(row['id'], row.get('begin', 0)):row for row in docs}
    if len(versions) < len(docs):
        revision_warnings.append('duplicate effective start within an accession')
    full_catalogue = 'records' in patch
    denied = dict(current.get('withdrawn', {})) if not full_catalogue else {}
    revocations = list(current.get('revocations', [])) if not full_catalogue else []
    for event in rows(patch.get('changes', []), 'edition changes'):
        try:
            change = Mutation.decode(event)
            if change.action == 'withdraw':
                cutoff = _revocation_cutoff(change)
                denied[change.key] = max(cutoff, denied.get(change.key, 0))
                revocations.append({
                    'id': change.key,
                    'at': change.recorded,
                    'invalid_at': cutoff,
                    'approval': approval_view(change.event, change.raw).state,
                    'approved': approval_view(change.event, change.raw).signed,
                    'book': book_of(change.event, change.raw, change.raw.get('meta') or {}),
                    'procedure': procedure_of(change.event, change.raw, change.raw.get('meta') or {}),
                })
            else:
                point = change.raw.get('begin', 0)
                original = versions.get((change.key, point))
                if original and change.recorded <= original.get('updated', point):
                    raise InputError('older record revision')
                versions[(change.key, point)] = change.raw
        except InputError as problem:
            revision_warnings.append(str(problem))
    ledger = sorted(versions.values(), key=lambda row:(row['id'], row.get('begin', 0)))
    return {'records':ledger, 'withdrawn':denied, 'revocations':revocations}, revision_warnings


def _revocation_cutoff(change: Mutation) -> int:
    for source in (change.event, change.raw, change.raw.get('meta') if isinstance(change.raw.get('meta'), dict) else {}):
        if not isinstance(source, dict):
            continue
        for key in ('effective_at', 'invalid_at', 'expires_at', 'expiry_at', 'revoke_at', 'until'):
            value = source.get(key)
            if value not in (None, ''):
                return integer(value, 'revocation invalidation time')
    return change.recorded


def _revocation_record(frame_data: dict, key: str) -> dict | None:
    for item in frame_data.get('revocations', []):
        if isinstance(item, dict) and item.get('id') == key:
            return item
    stop = frame_data.get('withdrawn', {}).get(key)
    if stop is not None:
        # 兼容只有 withdrawn 时间戳的旧状态：默认是已批准撤销。
        return {'id': key, 'invalid_at': integer(stop, 'withdrawal'), 'approved': True}
    return None


def _revocation_is_active(revocation: dict | None, at: int) -> bool:
    if not revocation or not revocation.get('approved', True):
        return False
    cutoff = integer(revocation.get('invalid_at', revocation.get('at', 0)), 'revocation expiry')
    return cutoff <= at  # 左闭右开：到达失效时刻即生效拒绝


def choose_source(frame, query):
    at = query.at
    groups = defaultdict(list)
    for item in frame.data.get('records', []):
        version = ManualSection.parse(item)
        if version.begin <= at and version.updated <= at:
            groups[version.key].append((item, version))
    chosen = []
    overlaps = 0
    held_drafts = []
    revoked_keys = []
    for key in sorted(groups):
        editions = sorted(groups[key], key=lambda rv:(rv[1].begin, rv[1].updated), reverse=True)
        overlaps += sum(live(version, at) for _row, version in editions) > 1
        revocation = _revocation_record(frame.data, key)
        selected = None
        for row, version in editions:
            approval = approval_view(row, version.manual_metadata, at=at)
            if approval.state in ('pending', 'rejected'):
                # 新稿未签或被驳回：不参与现行选择，继续找上一个已签准的有效版本，
                # 使旧条文继续在用。
                held_drafts.append({'record': key, 'revision_updated': version.updated,
                                    'state': approval.state, 'evidence': approval.source})
                continue
            if not live(version, at):
                continue
            selected = version
            break
        if selected is None:
            if _revocation_is_active(revocation, at):
                revoked_keys.append(key)
            continue
        cutoff = integer(revocation.get('invalid_at', 0), 'revocation expiry') if revocation else 0
        if (_revocation_is_active(revocation, at)
                and selected.updated <= cutoff):
            # 已批准撤销到达失效时间，且被撤销的正是当前版本：问答不得再引用。
            revoked_keys.append(key)
            continue
        chosen.append(selected)
    return tuple(chosen), {'active_conflicts': overlaps, 'held_drafts': held_drafts,
                            'revoked_keys': sorted(set(revoked_keys))}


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
