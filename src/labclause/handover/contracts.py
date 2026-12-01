"""交班裁定（handover adjudication）的纯契约与解析原语。

本模块只依赖 :mod:`labclause.domain`，不参与检索链路的副作用，便于被
``handbook_revisions.selection`` 与裁定服务共同复用。

业务词汇：

- ``book`` / ``handbook``：规程分册（同一道预约手续可能要查两本规程）。
- ``procedure``：手续键，例如 ``microscope-reservation``。
- 修订签准状态：``signed``（已签准）/ ``pending``（新稿未签）/ ``rejected``。
  档案里没有任何签准标记的旧条文视为已发布、已签准，保持历史行为。
- 结构化要求断言：``requirements`` 中的 ``dimension=value``，同一手续下
  同一单值维度出现不同取值即构成现行条文冲突。
"""

from dataclasses import dataclass, field
from typing import Any, Iterable

from ..domain import ManualSection, integer, wording

# --- 签准状态 -----------------------------------------------------------------

APPROVED = 'approved'
PENDING = 'pending'
REJECTED = 'rejected'
UNKNOWN = 'unknown'

_APPROVED_TOKENS = frozenset({
    'signed', 'approved', 'ratified', 'accepted', 'confirmed', 'authorized',
    'authorised', 'released', 'effective', 'ok', 'yes', 'true', '1', 'done',
    '已签准', '已签署', '已批准', '已核准', '签准', '批准', '核准', '已签', '通过',
})
_PENDING_TOKENS = frozenset({
    'pending', 'unsigned', 'draft', 'waiting', 'waiting-signature',
    'awaiting-signature', 'awaiting', 'in-review', 'review', 'new-draft',
    '未签', '待签', '待签署', '草稿', '新稿', '待批准', '待核准', '待审', '未批准', '未核准',
})
_REJECTED_TOKENS = frozenset({
    'rejected', 'refused', 'declined', 'denied', '驳回', '已驳回', '未通过', '否决', '退回',
})

_APPROVAL_STATE_KEYS = (
    'approval', 'signoff', 'sign_off', 'signature_state', 'approval_state',
    'review_state', 'state', 'status', 'result',
)
_APPROVED_FLAG_KEYS = ('signed', 'approved', 'is_signed', 'is_approved', 'signoff_ok')
_SIGN_TIME_KEYS = ('signed_at', 'approved_at', 'signoff_at', 'signed_time', 'approval_at', 'signed_on')
_BOOK_KEYS = ('book', 'handbook', 'manual', 'book_id', 'handbook_id', 'manual_id', 'volume', 'codex')
_PROCEDURE_KEYS = (
    'procedure', 'procedure_id', 'procedure_key', 'process', 'process_id',
    'topic', 'appointment_procedure', 'procedure_code',
)
_REQUIREMENT_KEYS = ('requirements', 'requirement_assertions', 'obligations')
_REQUIREMENT_SINGLE_KEYS = ('requirement', 'requirement_code', 'requirement_tag', 'obligation')


@dataclass(frozen=True)
class Approval:
    state: str = APPROVED
    signed_at: int | None = None
    source: str = 'legacy-published'

    @property
    def signed(self) -> bool:
        return self.state == APPROVED


def _as_int(value: Any) -> int | None:
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return int(value)
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def normalize_state(value: Any) -> str:
    """把各种签准写法归一到 approved/pending/rejected/unknown。"""
    if isinstance(value, bool):
        return APPROVED if value else PENDING
    if isinstance(value, dict):
        for key in ('state', 'status', 'approval', 'result', 'signoff'):
            if key in value:
                normalized = normalize_state(value[key])
                if normalized != UNKNOWN:
                    return normalized
        if value.get('signed') is True or value.get('approved') is True:
            return APPROVED
        if value.get('signed') is False or value.get('approved') is False:
            return PENDING
        return UNKNOWN
    if value is None:
        return UNKNOWN
    token = str(value).strip().casefold()
    if not token:
        return UNKNOWN
    if token in _APPROVED_TOKENS:
        return APPROVED
    if token in _PENDING_TOKENS:
        return PENDING
    if token in _REJECTED_TOKENS:
        return REJECTED
    # 中文短语里包含关键词时也尽量识别
    if any(word in token for word in ('未签', '待签', '草稿', '新稿', '待批准', '未批准', '待审')):
        return PENDING
    if any(word in token for word in ('驳回', '未通过', '否决', '退回')):
        return REJECTED
    if any(word in token for word in ('已签准', '已签署', '已批准', '已核准', '签准', '批准', '核准')):
        return APPROVED
    return UNKNOWN


def _mapping_sources(*sources: Any) -> Iterable[dict]:
    for source in sources:
        if isinstance(source, dict):
            yield source
        elif isinstance(source, ManualSection):
            yield source.manual_metadata


def first_field(*sources: Any, keys: tuple[str, ...]) -> Any:
    """按优先级在事件顶层、记录顶层与 meta 中取第一个非空字段。"""
    for source in _mapping_sources(*sources):
        for key in keys:
            if key in source and source[key] not in (None, '', [], {}):
                return source[key]
    return None


def approval_view(*sources: Any, at: int | None = None) -> Approval:
    """解析一条修订/条文的签准状态。

    没有任何签准标记时返回 ``approved``（档案中的现行条文默认为有权版本）。
    若给出 ``at``，签准时间晚于 ``at`` 的“已签”视为截至该时刻尚未签准。
    """
    state = UNKNOWN
    origin = 'legacy-published'
    for source in _mapping_sources(*sources):
        for key in _APPROVAL_STATE_KEYS:
            if key in source:
                normalized = normalize_state(source[key])
                if normalized != UNKNOWN:
                    state = normalized
                    origin = f'field:{key}'
                    break
        if state != UNKNOWN:
            break
        for key in _APPROVED_FLAG_KEYS:
            if key in source:
                normalized = normalize_state(source[key])
                if normalized != UNKNOWN:
                    state = normalized
                    origin = f'flag:{key}'
                    break
        if state != UNKNOWN:
            break
    signed_at = _as_int(first_field(*sources, keys=_SIGN_TIME_KEYS))
    if state == UNKNOWN:
        state = APPROVED
        origin = 'legacy-published'
    if state == APPROVED and signed_at is not None and at is not None and signed_at > at:
        # 标记为已签，但签准动作发生在裁定时刻之后：此刻仍未签准。
        return Approval(PENDING, signed_at, f'future-signoff@{signed_at}')
    return Approval(state, signed_at, origin)


def book_of(*sources: Any) -> str:
    value = first_field(*sources, keys=_BOOK_KEYS)
    if isinstance(value, dict):
        value = value.get('id') or value.get('code') or value.get('title') or value.get('name')
    return wording(value if value is not None else '', 'book', 128)


def book_label_of(*sources: Any) -> str:
    for source in _mapping_sources(*sources):
        meta = source.get('meta') if 'meta' in source and isinstance(source.get('meta'), dict) else source
        for key in ('book_label', 'handbook_label', 'manual_title', 'book_title', 'book_name'):
            if isinstance(meta, dict) and meta.get(key):
                return wording(meta[key], 'book label', 200)
        book = source.get('book')
        if isinstance(book, dict):
            return wording(book.get('title') or book.get('name') or book.get('label') or '', 'book label', 200)
    return ''


def procedure_of(*sources: Any) -> str:
    value = first_field(*sources, keys=_PROCEDURE_KEYS)
    if isinstance(value, dict):
        value = value.get('id') or value.get('code') or value.get('key') or value.get('name')
    return wording(value if value is not None else '', 'procedure', 128)


# --- 结构化要求断言 -----------------------------------------------------------

@dataclass(frozen=True)
class Requirement:
    dimension: str
    value: str
    polarity: str = 'assert'  # assert | negate

    def code(self) -> str:
        prefix = 'not-' if self.polarity == 'negate' else ''
        return f'{prefix}{self.dimension}={self.value}'


def _parse_requirement_token(token: Any) -> Requirement | None:
    if isinstance(token, Requirement):
        return token
    if isinstance(token, dict):
        dimension = token.get('dimension') or token.get('key') or token.get('code') or token.get('name')
        value = token.get('value') or token.get('state') or token.get('requirement') or token.get('result')
        polarity = 'negate' if token.get('polarity') == 'negate' or token.get('negated') is True or token.get('negative') is True else 'assert'
        if dimension is None and value is not None and isinstance(value, str) and ('=' in value or ':' in value):
            return _parse_requirement_token(value)
        if dimension is None:
            dimension = token.get('tag') or token.get('label')
        if dimension is None or value is None:
            return None
        return Requirement(wording(dimension, 'requirement dimension', 96),
                           wording(value, 'requirement value', 120), polarity)
    text = wording(token if token is not None else '', 'requirement', 200)
    if not text:
        return None
    polarity = 'negate' if text.startswith(('not-', 'no-', 'without-', '非', '不', '无')) else 'assert'
    body = text
    for sep in ('=', '：', ':'):
        if sep in body:
            dimension, value = body.split(sep, 1)
            return Requirement(wording(dimension, 'requirement dimension', 96).removeprefix('not-'),
                               wording(value, 'requirement value', 120), polarity)
    # 裸代码：把整段当作 dimension=code
    return Requirement(text.casefold().replace(' ', '-'), text, 'assert')


def parse_requirements(*sources: Any) -> tuple[Requirement, ...]:
    found: list[Requirement] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        req = _parse_requirement_token(raw)
        if req is None:
            return
        key = (req.dimension, req.value, req.polarity)
        if key not in seen:
            seen.add(key)
            found.append(req)

    for source in _mapping_sources(*sources):
        for key in _REQUIREMENT_KEYS:
            if key in source and isinstance(source[key], list):
                for item in source[key]:
                    add(item)
        for key in _REQUIREMENT_SINGLE_KEYS:
            if key in source and source[key] not in (None, ''):
                add(source[key])
    return tuple(found)


# --- 统一的条文视图 -----------------------------------------------------------

@dataclass(frozen=True)
class Clause:
    key: str
    label: str
    text: str
    section: str
    book: str
    book_label: str
    procedure: str
    meta: dict = field(default_factory=dict)
    requirements: tuple[Requirement, ...] = ()
    updated: int = 0

    @classmethod
    def from_section(cls, record: ManualSection) -> 'Clause':
        return cls(record.key, record.label, record.text,
                   wording(record.manual_metadata.get('section', ''), 'section', 120),
                   book_of(record.manual_metadata), book_label_of(record.manual_metadata),
                   procedure_of(record.manual_metadata), dict(record.manual_metadata),
                   parse_requirements(record.manual_metadata), record.updated)

    @classmethod
    def from_row(cls, row: dict) -> 'Clause':
        try:
            section = ManualSection.parse(row)
        except Exception:
            meta = row.get('meta') if isinstance(row.get('meta'), dict) else {}
            return cls(wording(row.get('id', ''), 'id', 80), wording(row.get('label', ''), 'label', 200),
                       wording(row.get('text', ''), 'body'), wording(meta.get('section', ''), 'section', 120),
                       book_of(row, meta), book_label_of(row, meta), procedure_of(row, meta),
                       dict(meta), parse_requirements(row, meta), int(row.get('updated', 0) or 0))
        return cls.from_section(section)


def idempotency_key_of(envelope: dict) -> str:
    """批次幂等键：显式键优先，其次 batch.id / batch_id。"""
    for key in ('idempotency_key', 'idem_key', 'dedup_key', 'idempotency_token', 'request_key'):
        value = envelope.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    value = envelope.get('batch_id')
    if isinstance(value, str) and value.strip():
        return value.strip()
    batch = envelope.get('batch')
    if isinstance(batch, dict):
        value = batch.get('id') or batch.get('batch_id') or batch.get('key')
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def handover_at_of(envelope: dict, default: int) -> int:
    for key in ('handover_at', 'adjudicate_at', 'check_at', 'shift_at'):
        value = envelope.get(key)
        parsed = _as_int(value)
        if parsed is not None:
            return parsed
    batch = envelope.get('batch')
    if isinstance(batch, dict):
        for key in ('at', 'handover_at', 'adjudicate_at'):
            parsed = _as_int(batch.get(key))
            if parsed is not None:
                return parsed
    effective = _as_int(envelope.get('effective'))
    return effective if effective is not None else default
