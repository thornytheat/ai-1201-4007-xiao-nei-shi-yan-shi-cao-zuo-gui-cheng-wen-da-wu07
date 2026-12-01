from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
import json
import re
from unicodedata import category, normalize


class InputError(ValueError):
    """A submitted record or query violates its contract."""


class RevisionConflict(InputError):
    """The writer's view of the active version is stale."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return sha256(canonical(value).encode()).hexdigest()


def object_value(value, label):
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise InputError(f'{label}: expected object')
    return value


def rows(value, label, ceiling=1000):
    if not isinstance(value, list) or len(value) > ceiling:
        raise InputError(f'{label}: invalid list length')
    return value


def wording(value, label, ceiling=4000):
    if not isinstance(value, str) or len(value) > ceiling:
        raise InputError(f'{label}: invalid text')
    return value.strip()


def integer(value, label, minimum=0, maximum=2**52):
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError(f'{label}: expected integer in [{minimum}, {maximum}]')
    return value


def number(value, label, minimum=-1e9, maximum=1e9):
    if type(value) not in (int, float) or not minimum <= value <= maximum or not isfinite(value):
        raise InputError(f'{label}: number outside allowed range')
    return float(value)


def string_set(items, label):
    return frozenset(wording(item, label, 100) for item in rows(items, label, 64)) - {''}


@dataclass(frozen=True)
class Span:
    text: str
    start: int
    end: int


def tokens(original):
    # Cluster combining marks before normalizing so expanded/composed text retains
    # the source interval, including when a ligature expands to multiple letters.
    folded = []
    origin = []
    offset = 0
    while offset < len(original):
        end = offset + 1
        while end < len(original) and category(original[end]).startswith('M'):
            end += 1
        chars = normalize('NFKC', original[offset:end]).casefold()
        folded.append(chars)
        origin.extend([(offset, end)] * len(chars))
        offset = end
    return tuple(Span(match.group(), origin[match.start()][0], origin[match.end()-1][1])
                 for match in re.finditer(r'[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+', ''.join(folded)))


def terms(text):
    return tuple(span.text for span in tokens(text))


@dataclass(frozen=True)
class BenchReader:
    key: str
    roles: frozenset[str] = frozenset()
    operator: bool = False


@dataclass(frozen=True)
class ManualRevision:
    cursor: int
    generation: int
    digest: str


@dataclass(frozen=True)
class PublicationView:
    manual_release: ManualRevision
    data: dict


@dataclass(frozen=True)
class ProcedureQuestion:
    actor: BenchReader
    text: str
    procedure_terms: tuple[str, ...]
    at: int
    limit: int
    question_scope: dict
    reference_notes: tuple[str, ...] = ()
    session: str = ''
    turn: int = 0


def make_query(raw, actor, now, procedure_terms=None, reference_notes=(), context_transform=dict):
    object_value(raw, 'query')
    text = wording(raw.get('text', ''), 'text', 600)
    at = integer(raw.get('at', now), 'at')
    limit = integer(raw.get('limit', 3), 'limit', 1, 20)
    session = wording(raw.get('session', ''), 'session', 80)
    turn = integer(raw.get('turn', 0), 'turn', 0, 100000)
    if bool(session) != bool(turn):
        raise InputError('session and positive turn must appear together')
    question_scope = context_transform(object_value(raw.get('context', {}), 'context'))
    return ProcedureQuestion(actor, text, terms(text) if procedure_terms is None else tuple(procedure_terms), at, limit, question_scope,
                 tuple(reference_notes), session, turn)


@dataclass(frozen=True)
class ManualSection:
    key: str
    label: str
    group: str
    begin: int
    until: int
    updated: int
    text: str
    tags: tuple[str, ...]
    roles: frozenset[str]
    manual_metadata: dict

    @classmethod
    def parse(cls, raw):
        object_value(raw, 'record')
        key = wording(raw.get('id', ''), 'id', 80)
        label = wording(raw.get('label', ''), 'label', 200)
        if not key or not label:
            raise InputError('record id and label required')
        begin = integer(raw.get('begin', 0), 'begin')
        until = integer(raw.get('until', 2**52), 'until')
        if begin >= until:
            raise InputError('invalid effective interval')
        return cls(key, label, wording(raw.get('group', 'general'), 'group', 80), begin, until,
                   integer(raw.get('updated', begin), 'updated'), wording(raw.get('text', ''), 'body'),
                   tuple(sorted(string_set(raw.get('tags', []), 'tags'))), string_set(raw.get('roles', []), 'roles'),
                   object_value(raw.get('meta', {}), 'meta'))


@dataclass(frozen=True)
class VisibleProcedures:
    manual_release: ManualRevision
    records: tuple[ManualSection, ...]
    publication_data: dict = field(default_factory=dict)
    revision_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PassageEvidence:
    record: ManualSection
    score: float
    recall_channels: tuple[str, ...]
    excerpt_proof: dict = field(default_factory=dict)


def live(record, at):
    return record.begin <= at < record.until and record.updated <= at


def fresh(records, at):
    return tuple(record for record in records if live(record, at))


def read_records(raw):
    found = {}
    rejected = []
    for index, row in enumerate(rows(raw, 'records')):
        try:
            rec = ManualSection.parse(row)
            if rec.key in found:
                raise InputError('duplicate record key')
            found[rec.key] = rec
        except InputError as reason:
            rejected.append(f'row {index + 1}: {reason}')
    return tuple(found.values()), tuple(rejected)


def is_visible(record, actor):
    return not record.roles or bool(record.roles & actor.roles)



def bounded_range(value, label, ceiling_min, ceiling_max):
    bounds = rows(value, label, 2)
    if len(bounds) != 2:
        raise InputError(f'{label}: provide both bounds')
    low = number(bounds[0], label, ceiling_min, ceiling_max)
    high = number(bounds[1], label, ceiling_min, ceiling_max)
    if high < low:
        raise InputError(f'{label}: upper bound must not precede lower bound')
    return [low, high]


def working_window(raw, label, smallest, longest):
    window = rows(raw, label, 2)
    if len(window) != 2:
        raise InputError(f'{label}: availability requires two timestamps')
    starts = integer(window[0], label)
    finishes = integer(window[1], label)
    if not smallest <= finishes - starts <= longest:
        raise InputError(f'{label}: invalid operating duration')
    return [starts, finishes]


def classified_labels(values, label, maximum):
    found = string_set(rows(values,label,maximum), label)
    return sorted(found)
