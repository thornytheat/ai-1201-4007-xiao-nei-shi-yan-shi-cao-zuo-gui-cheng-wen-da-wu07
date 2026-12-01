"""把一批修订逐条裁定为交班时刻的生效状态，并汇总冲突。

裁定只读取发布后的状态帧与批次原始事件，不产生新的发布游标；
幂等重试时回执里的裁定块由同一份信封与同一个裁定时刻确定性生成。
"""

from types import SimpleNamespace
from typing import Any

from ..domain import integer, object_value, rows, wording
from ..handbook_revisions.selection import choose_source
from .conflicts import detect_conflicts, clauses_from_sections
from .contracts import (
    APPROVED, PENDING, REJECTED, Approval, approval_view, book_label_of, book_of,
    handover_at_of, idempotency_key_of, procedure_of,
)

# 裁定结论码
EFFECTIVE_ON_TIME = 'effective-on-time'
HELD_UNSIGNED_DRAFT = 'held-unsigned-draft'
NOT_YET_EFFECTIVE = 'not-yet-effective'
REVISION_REJECTED = 'revision-rejected'
REVOKED_AT_EXPIRY = 'revoked-at-expiry'
REVOCATION_SCHEDULED = 'revocation-scheduled'
REVOCATION_UNAPPROVED = 'revocation-unapproved'
INVALID_EVENT = 'invalid-event'

_VERDICT_ORDER = (
    EFFECTIVE_ON_TIME, HELD_UNSIGNED_DRAFT, NOT_YET_EFFECTIVE, REVISION_REJECTED,
    REVOKED_AT_EXPIRY, REVOCATION_SCHEDULED, REVOCATION_UNAPPROVED, INVALID_EVENT,
)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return integer(value if value is not None else default, 'batch time', 0, 4503599627370496)
    except Exception:
        return default


def _event_parts(event: dict) -> tuple[dict, dict]:
    record = event.get('record')
    record = record if isinstance(record, dict) else {}
    meta = record.get('meta')
    meta = meta if isinstance(meta, dict) else {}
    return record, meta


def _timing_reasons(*, approval: Approval, begin: int, until: int, event_at: int, at: int) -> list[str]:
    reasons: list[str] = []
    if approval.state == APPROVED and approval.signed_at is not None and approval.signed_at > at:
        reasons.append(f'signoff at {approval.signed_at} is after handover {at}')
    if begin > at:
        reasons.append(f'effective begin {begin} is after handover {at}')
    if until <= at:
        reasons.append(f'valid interval ended at {until}')
    if event_at > at:
        reasons.append(f'revision event time {event_at} is after handover {at}')
    return reasons


def classify_event(position: int, event: Any, frame_data: dict, at: int,
                   current_updated: dict[str, int]) -> dict:
    base = {'position': position, 'action': '', 'record_id': '', 'book': '', 'book_label': '',
            'procedure': '', 'verdict': INVALID_EVENT, 'state': 'invalid', 'approved': False,
            'signed_at': None, 'effective_at': None, 'event_at': None, 'is_current': False,
            'reasons': []}
    if not isinstance(event, dict):
        base['reasons'] = ['delta event must be an object']
        return base
    action = wording(event.get('action', ''), 'action', 16)
    record, meta = _event_parts(event)
    record_id = wording(event.get('id') or record.get('id', ''), 'revision id', 80)
    base.update(action=action, record_id=record_id,
                book=book_of(event, record, meta), book_label=book_label_of(event, record, meta),
                procedure=procedure_of(event, record, meta),
                event_at=_as_int(event.get('at', record.get('updated', 0))))
    if action not in ('upsert', 'withdraw') or not record_id:
        base['reasons'] = [f'unsupported delta action {action!r} or missing id']
        return base

    approval = approval_view(event, record, meta, at=at)
    base['approved'] = approval.signed
    base['signed_at'] = approval.signed_at

    if action == 'upsert':
        begin = _as_int(record.get('begin', 0))
        until = _as_int(record.get('until', 4503599627370496), 4503599627370496)
        base['effective_at'] = begin
        timing = _timing_reasons(approval=approval, begin=begin, until=until,
                                 event_at=base['event_at'] or begin, at=at)
        version_updated = base['event_at'] or _as_int(record.get('updated', begin))
        base['is_current'] = current_updated.get(record_id) == version_updated
        if approval.state == REJECTED:
            base.update(verdict=REVISION_REJECTED, state=REJECTED,
                        reasons=['revision draft was rejected and must not be cited'])
        elif approval.state == PENDING:
            base.update(verdict=HELD_UNSIGNED_DRAFT, state=PENDING,
                        reasons=['new draft is not signed; the previous current clause remains in force']
                                + ([approval.source] if approval.source != 'legacy-published' else []))
        elif timing:
            base.update(verdict=NOT_YET_EFFECTIVE, state=NOT_YET_EFFECTIVE, reasons=timing)
        else:
            base.update(verdict=EFFECTIVE_ON_TIME, state=APPROVED,
                        reasons=['signed revision is within its effective window at handover'])
        return base

    # withdraw：已批准撤销 + 失效时刻（默认取事件 at，也支持显式 effective_at）
    cutoff = None
    for source in (event, meta, record):
        if not isinstance(source, dict):
            continue
        for key in ('effective_at', 'invalid_at', 'expires_at', 'expiry_at', 'revoke_at', 'until'):
            if source.get(key) not in (None, ''):
                cutoff = _as_int(source[key], base['event_at'])
                break
        if cutoff is not None:
            break
    if cutoff is None:
        cutoff = base['event_at']
    base['effective_at'] = cutoff
    base['is_current'] = record_id in current_updated
    if approval.state == REJECTED:
        base.update(verdict=REVISION_REJECTED, state=REJECTED,
                    reasons=['withdrawal was rejected'])
    elif approval.state == PENDING:
        base.update(verdict=REVOCATION_UNAPPROVED, state=PENDING,
                    reasons=['revocation is not approved yet; clause stays in force'])
    elif at >= cutoff:
        base.update(verdict=REVOKED_AT_EXPIRY, state=REVOKED_AT_EXPIRY,
                    reasons=[f'approved revocation reached invalidation time {cutoff} at handover {at}'])
    else:
        base.update(verdict=REVOCATION_SCHEDULED, state='scheduled',
                    reasons=[f'revocation takes effect at {cutoff}; handover is {at}'])
    return base


def _summary(verdicts: list[dict]) -> dict[str, int]:
    summary = {code: 0 for code in _VERDICT_ORDER}
    for verdict in verdicts:
        summary[verdict['verdict']] = summary.get(verdict['verdict'], 0) + 1
    summary['total'] = len(verdicts)
    summary['effective'] = summary[EFFECTIVE_ON_TIME] + summary[REVOKED_AT_EXPIRY]
    summary['held_or_blocked'] = (summary[HELD_UNSIGNED_DRAFT] + summary[NOT_YET_EFFECTIVE]
                                   + summary[REVISION_REJECTED] + summary[REVOCATION_UNAPPROVED]
                                   + summary[INVALID_EVENT])
    return summary


def adjudicate_batch(envelope: dict, frame: Any, at: int | None = None) -> dict:
    """对一个发布信封中的全部 change 事件做交班裁定。

    ``frame`` 是发布后的 :class:`PublicationView`（或至少带 ``data`` 的对象）。
    """
    submitted = object_value(envelope, 'batch publication')
    point = at if at is not None else handover_at_of(submitted, 0)
    patch = submitted.get('patch')
    patch = patch if isinstance(patch, dict) else {}
    events = rows(patch.get('changes', []), 'batch changes', 1000)

    chosen, _reading = choose_source(frame, SimpleNamespace(at=point))
    current_updated = {record.key: record.updated for record in chosen}

    verdicts = [classify_event(index + 1, event, frame.data, point, current_updated)
                for index, event in enumerate(events)]
    conflicts = detect_conflicts(clauses_from_sections(chosen))

    batch_meta = submitted.get('batch') if isinstance(submitted.get('batch'), dict) else {}
    report = {
        'batch_id': idempotency_key_of(submitted) or wording(batch_meta.get('id', ''), 'batch id', 128),
        'title': wording(batch_meta.get('title', ''), 'batch title', 200),
        'adjudicated_at': point,
        'cursor': frame.manual_release.cursor,
        'generation': frame.manual_release.generation,
        'digest': frame.manual_release.digest,
        'item_count': len(verdicts),
        'summary': _summary(verdicts),
        'verdicts': verdicts,
        'conflicts': [conflict.to_dict() for conflict in conflicts],
        'issues': list(frame.data.get('issues', [])),
        'effective_record_ids': [v['record_id'] for v in verdicts if v['verdict'] == EFFECTIVE_ON_TIME],
        'held_unsigned_ids': [v['record_id'] for v in verdicts if v['verdict'] == HELD_UNSIGNED_DRAFT],
        'revoked_ids': [v['record_id'] for v in verdicts if v['verdict'] == REVOKED_AT_EXPIRY],
    }
    return report
