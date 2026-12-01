from dataclasses import dataclass, field
from ..domain import InputError, integer, number, string_set, wording


@dataclass(frozen=True)
class Instruction:
    status: str
    items: tuple[dict, ...] = ()
    checks: tuple[str, ...] = ()
    anchor: str = ''
    details: dict = field(default_factory=dict)

    @classmethod
    def manual(cls, reason, **details):
        return cls('manual-review', checks=(reason,), details=details)


def integral(record, key, default, smallest=0, largest=100000):
    return integer(record.manual_metadata.get(key, default), key, smallest, largest)


def identifier(record, key, default=''):
    return wording(record.manual_metadata.get(key, default), key, 120)


def percentage(numerator, denominator):
    return round(numerator/denominator, 6) if denominator else 0.0


def serialized(instruction):
    return {'status':instruction.status, 'items':instruction.items, 'checks':instruction.checks,
            'details':instruction.details}
