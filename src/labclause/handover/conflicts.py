"""现行条文之间的手续要求冲突检测与撤销引用防护。

冲突来源有三层，全部基于“当前有效条文”：

1. 结构化要求断言（``meta.requirements``）：同一 ``procedure`` 下同一单值
   维度出现互异取值（例如受理凭证介质 ``intake_medium=online`` 与
   ``=paper``）。
2. 显式冲突声明（``meta.conflicts_with`` / ``meta.conflicts``）。
3. 保守的文本对立信号：同一手续主题上一条肯定、另一条否定，或介质/签准
   方式出现明确对立。只在两侧信号都干净时触发，避免把同一句里的让步表述
   误判成自相矛盾。
"""

from dataclasses import dataclass
from collections.abc import Iterable
import re

from ..domain import ManualSection, integer
from .contracts import Clause, Requirement, parse_requirements, procedure_of

CONFLICT_REASON = 'conflicting-current-requirements'
REVOCATION_REASON = 'approved-revocation-refused'


@dataclass(frozen=True)
class ConflictParty:
    record_id: str
    section: str
    book: str
    book_label: str
    label: str
    dimension: str
    value: str
    quotation: str = ''

    def to_dict(self) -> dict:
        return {'record_id': self.record_id, 'section': self.section, 'book': self.book,
                'book_label': self.book_label, 'label': self.label,
                'dimension': self.dimension, 'value': self.value, 'quotation': self.quotation}


@dataclass(frozen=True)
class Conflict:
    procedure: str
    kind: str
    dimension: str
    parties: tuple[ConflictParty, ...]
    reason: str = CONFLICT_REASON

    def to_dict(self) -> dict:
        return {'reason': self.reason, 'kind': self.kind, 'procedure': self.procedure,
                'dimension': self.dimension, 'parties': [party.to_dict() for party in self.parties]}


# --- 文本对立信号 -------------------------------------------------------------

# 每个主题给出“肯定要求”和“否定/豁免”两组正则；命中即得到该主题的极性。
_TEXT_TOPICS: dict[str, dict[str, tuple[re.Pattern, ...]]] = {
    'booking-signature': {
        'affirm': (
            re.compile(r'requires?[^。\n.;！？]{0,60}?\bsigned\b', re.I),
            re.compile(r'must\b[^。\n.;！？]{0,40}?\bsigned\b', re.I),
            re.compile(r'needs?[^。\n.;！？]{0,40}?\bsign(?:ature|-?off)?\b', re.I),
            re.compile(r'\bsigned\b[^。\n.;！？]{0,30}?(?:booking|reservation|sheet|slip|form)', re.I),
            re.compile(r'(?:需要|须|必须|应)[^。\n；;]{0,24}?签(?:字|名|准|署)?'),
            re.compile(r'凭[^。\n；;]{0,20}?签(?:字|名|准)'),
        ),
        'negate': (
            re.compile(r'(?:does not|doesn\'t|do not|don\'t|not|no|without|waives?|waived|exempt(?:ed)?)\b[^。\n.;！？]{0,48}?\bsign(?:ed|ature|-?off)?\b', re.I),
            re.compile(r'(?:无需|不需要|不用|免于?|免除)[^。\n；;]{0,20}?签(?:字|名|准|署)?'),
            re.compile(r'免签(?:字|名|准)?'),
        ),
    },
    'booking-medium': {
        'paper': (
            re.compile(r'paper\s+(?:booking|reservation|intake|booking\s+sheet|booking\s+slip|sheet|slip|form)', re.I),
            re.compile(r'paper\s+(?:signed\s+)?(?:booking\s+)?(?:sheet|slip|form)', re.I),
            re.compile(r'纸质[^。\n；;]{0,12}(?:预约|预订|登记|凭条|单据|表单|申请单)?'),
            re.compile(r'纸张[^。\n；;]{0,12}(?:预约|预订|登记|凭条|单据)?'),
        ),
        'electronic': (
            re.compile(r'\b(?:online|electronic|e-?sign(?:ed|ature)?|digital)\b[^。\n.;！？]{0,40}?(?:booking|reservation|intake|sheet|slip|form|signature)?', re.I),
            re.compile(r'(?:线上|网上|电子)[^。\n；;]{0,16}(?:预约|预订|签(?:名|字|准|署)?|表单|单据|登记)?'),
        ),
    },
}


def _quotation(text: str, match: re.Match) -> str:
    start = max(0, match.start() - 12)
    end = min(len(text), match.end() + 12)
    return text[start:end].strip()[:160]


def text_signals(clause: Clause) -> dict[str, set[str]]:
    """返回 {主题: {极性/取值}}，只收录该条文明确表达的信号。"""
    signals: dict[str, set[str]] = {}
    for topic, groups in _TEXT_TOPICS.items():
        found: set[str] = set()
        for polarity, patterns in groups.items():
            for pattern in patterns:
                match = pattern.search(clause.text)
                if match:
                    found.add(polarity)
                    break
        if found:
            signals[topic] = found
    return signals


def _party(clause: Clause, dimension: str, value: str, quotation: str = '') -> ConflictParty:
    return ConflictParty(clause.key, clause.section, clause.book, clause.book_label,
                         clause.label, dimension, value, quotation)


def _structured_conflicts(group: list[Clause], procedure: str) -> list[Conflict]:
    conflicts: list[Conflict] = []
    by_dimension: dict[str, dict[str, list[Clause]]] = {}
    for clause in group:
        for req in clause.requirements:
            if req.polarity != 'assert':
                continue
            bucket = by_dimension.setdefault(req.dimension, {})
            bucket.setdefault(req.value, []).append(clause)
    for dimension, values in sorted(by_dimension.items()):
        if len(values) < 2:
            continue
        parties = []
        for value, clauses in sorted(values.items()):
            for clause in clauses:
                parties.append(_party(clause, dimension, value))
        conflicts.append(Conflict(procedure=procedure, kind='structured-requirement',
                                  dimension=dimension, parties=tuple(parties)))
    return conflicts


def _declared_conflicts(group: list[Clause], procedure: str) -> list[Conflict]:
    by_id = {clause.key: clause for clause in group}
    conflicts: list[Conflict] = []
    for clause in group:
        targets: list[tuple[str, str]] = []
        raw_targets = clause.meta.get('conflicts_with')
        if isinstance(raw_targets, list):
            for target in raw_targets:
                if isinstance(target, str):
                    targets.append((target, 'explicit'))
                elif isinstance(target, dict):
                    ref = target.get('id') or target.get('record') or target.get('key')
                    if ref:
                        targets.append((str(ref), str(target.get('reason', 'declared'))))
        raw_conflicts = clause.meta.get('conflicts')
        if isinstance(raw_conflicts, list):
            for item in raw_conflicts:
                if isinstance(item, dict):
                    ref = item.get('with') or item.get('id') or item.get('record')
                    if ref:
                        targets.append((str(ref), str(item.get('reason', 'declared'))))
                elif isinstance(item, str):
                    targets.append((item, 'explicit'))
        for ref, kind in targets:
            other = by_id.get(ref)
            if other is None or other.key == clause.key:
                continue
            dimension = 'declared-conflict'
            parties = (_party(clause, dimension, f'conflicts:{ref}'),
                       _party(other, dimension, f'conflicts-with:{clause.key}'))
            if not any(set(p.record_id for p in c.parties) == {clause.key, other.key} for c in conflicts):
                conflicts.append(Conflict(procedure=procedure, kind=f'declared-{kind}',
                                          dimension=dimension, parties=parties))
    return conflicts


def _text_conflicts(group: list[Clause], procedure: str) -> list[Conflict]:
    conflicts: list[Conflict] = []
    for left_index, left in enumerate(group):
        left_signals = text_signals(left)
        for right in group[left_index + 1:]:
            right_signals = text_signals(right)
            for topic in sorted(set(left_signals) & set(right_signals)):
                ls, rs = left_signals[topic], right_signals[topic]
                pair = None
                if 'affirm' in ls and 'negate' in rs:
                    pair = ('polarity', 'affirm-vs-negate', left, right)
                elif 'negate' in ls and 'affirm' in rs:
                    pair = ('polarity', 'negate-vs-affirm', right, left)
                elif {'paper'} & ls and {'electronic'} & rs:
                    pair = ('medium', 'paper-vs-electronic', left, right)
                elif {'electronic'} & ls and {'paper'} & rs:
                    pair = ('medium', 'electronic-vs-paper', right, left)
                if pair is None:
                    continue
                dimension, kind, affirmed, opposed = pair
                quote_a = next((m.group() for pat in _TEXT_TOPICS[topic].get(
                    'affirm' if dimension == 'polarity' else ('paper' if 'paper' in text_signals(affirmed)[topic] else 'electronic'), ())
                    for m in [pat.search(affirmed.text)] if m), '')
                quote_b = ''
                patterns = _TEXT_TOPICS[topic].get('negate' if dimension == 'polarity' else (
                    'electronic' if 'electronic' in text_signals(opposed)[topic] else 'paper'), ())
                for pattern in patterns:
                    match = pattern.search(opposed.text)
                    if match:
                        quote_b = _quotation(opposed.text, match)
                        break
                parties = (_party(affirmed, topic, 'affirmed', quote_a),
                           _party(opposed, topic, 'opposed', quote_b))
                conflicts.append(Conflict(procedure=procedure or 'query-scope', kind=f'text-{kind}',
                                          dimension=topic, parties=parties))
    return conflicts


def detect_conflicts(clauses: Iterable[Clause], *, include_text: bool = True) -> list[Conflict]:
    """检测一组现行条文内部的手续要求冲突，按手续分组并去重。"""
    clauses = tuple(clauses)
    groups: dict[str, list[Clause]] = {}
    for clause in clauses:
        groups.setdefault(clause.procedure or '__unassigned__', []).append(clause)
    results: list[Conflict] = []
    seen: set[frozenset[str]] = set()
    for procedure, group in sorted(groups.items()):
        if procedure == '__unassigned__':
            # 没有手续标记时，只允许保守的文本对立检测在查询候选集内发挥作用。
            batch = _text_conflicts(group, '') if include_text else []
        else:
            batch = _structured_conflicts(group, procedure) + _declared_conflicts(group, procedure)
            if include_text:
                batch += _text_conflicts(group, procedure)
        for conflict in batch:
            key = frozenset(party.record_id for party in conflict.parties)
            dedup = (conflict.kind, conflict.dimension, tuple(sorted(key)))
            if dedup in seen:
                continue
            seen.add(dedup)
            results.append(conflict)
    return results


def clauses_from_sections(records: Iterable[ManualSection]) -> tuple[Clause, ...]:
    return tuple(Clause.from_section(record) for record in records)


def conflict_for_sections(records: Iterable[ManualSection]) -> Conflict | None:
    """问答链路使用：返回候选现行条文中的第一处冲突。"""
    conflicts = detect_conflicts(clauses_from_sections(records))
    return conflicts[0] if conflicts else None


# --- 已批准撤销的引用防护 ------------------------------------------------------

def revocation_index(frame_data: dict) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for item in frame_data.get('revocations', []):
        if isinstance(item, dict) and item.get('id'):
            index[item['id']] = item
    # 兼容只写了 withdrawn 时间戳的旧档案
    for key, cutoff in frame_data.get('withdrawn', {}).items():
        index.setdefault(key, {'id': key, 'invalid_at': integer(cutoff, 'withdrawal'),
                              'approved': True, 'approval': 'approved'})
    return index


def active_revocation(frame_data: dict, key: str, at: int) -> dict | None:
    revocation = revocation_index(frame_data).get(key)
    if revocation is None:
        return None
    if not revocation.get('approved', True):
        return None
    cutoff = integer(revocation.get('invalid_at', revocation.get('at', 0)), 'revocation expiry')
    if cutoff <= at:  # 半开区间：失效时刻起拒绝引用
        return revocation
    return None


def citation_revocation_blocks(frame_data: dict, cited_keys: Iterable[str], at: int) -> list[dict]:
    blocked = []
    for key in sorted(set(cited_keys)):
        revocation = active_revocation(frame_data, key, at)
        if revocation is not None:
            blocked.append({'record_id': key, 'invalid_at': revocation.get('invalid_at'),
                            'reason': REVOCATION_REASON})
    return blocked
