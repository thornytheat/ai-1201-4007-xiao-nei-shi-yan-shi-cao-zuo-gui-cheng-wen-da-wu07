from dataclasses import dataclass
from ..domain import InputError, integer, object_value, string_set, wording


@dataclass(frozen=True)
class Admission:
    key: str
    diagnostics: tuple[str, ...] = ()
    enrichment: dict | None = None

    @property
    def allowed(self):
        return self.enrichment is not None

    @classmethod
    def permit(cls, key, **metadata):
        return cls(key, (), metadata)

    @classmethod
    def deny(cls, key, *reasons):
        return cls(key, tuple(reasons))


@dataclass(frozen=True)
class Restriction:
    key: str
    zones: frozenset[str]
    start: int
    end: int
    reason: str

    @classmethod
    def from_row(cls, raw):
        row = object_value(raw, 'restriction')
        start = integer(row.get('begin', 0), 'restriction begin')
        end = integer(row.get('until', 0), 'restriction end')
        key = wording(row.get('id', ''), 'restriction id', 80)
        if start >= end or not key:
            raise InputError('invalid restriction timing or id')
        return cls(key, string_set(row.get('zones', []), 'restriction zones'), start, end,
                   wording(row.get('reason', 'unavailable'), 'restriction reason', 120))

    def applies(self, record, query):
        return self.key in (record.key, '*') and self.start <= query.at < self.end and (
            not self.zones or query.question_scope.get('zone', '') in self.zones)


@dataclass(frozen=True)
class HoldIndex:
    records: dict
    all_records: tuple[Restriction, ...]
    invalid: int

    @classmethod
    def parse(cls, holds):
        identified = {}
        global_holds = []
        errors = 0
        for raw in holds:
            try:
                interval = Restriction.from_row(raw)
            except InputError:
                errors += 1
                continue
            if interval.key == '*':
                global_holds.append(interval)
            else:
                identified.setdefault(interval.key, []).append(interval)
        return cls(identified, tuple(global_holds), errors)

    def blocked(self, record, query):
        matching = (*self.all_records,*self.records.get(record.key,()))
        return tuple(sorted({entry.reason for entry in matching if entry.applies(record,query)}))
