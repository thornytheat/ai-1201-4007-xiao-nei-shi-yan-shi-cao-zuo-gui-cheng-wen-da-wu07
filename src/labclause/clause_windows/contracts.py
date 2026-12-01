from collections import Counter
from dataclasses import dataclass
from math import fsum, isfinite
from ..domain import InputError, PassageEvidence, integer, terms


@dataclass(frozen=True)
class Evidence:
    channel: str
    strength: float
    details: dict

    def offer(self, record):
        if not isfinite(self.strength) or self.strength < 0:
            raise InputError('retrieval score must be finite and nonnegative')
        return PassageEvidence(record, self.strength, (self.channel,), self.details)


@dataclass(frozen=True)
class Lexicon:
    labels: tuple[str, ...]
    body: tuple[str, ...]
    attributes: tuple[str, ...]

    @classmethod
    def build(cls, record):
        published = record.manual_metadata.get('_published_terms')
        if isinstance(published,list) and len(published)==3:
            return cls(*(tuple(part) for part in published))
        label = terms(record.label)
        body = terms(record.text)
        attr = tuple(piece for tag in record.tags for piece in terms(tag))
        return cls(label, body, attr)

    def counts(self, weights=(3, 1, 2)):
        count = Counter()
        for sequence, weight in zip((self.labels, self.body, self.attributes), weights):
            for word in sequence:
                count[word] += weight
        return count

    def sentence_terms(self):
        return set(self.labels) | set(self.body) | set(self.attributes)


def reciprocal(votes, weight):
    base = integer(weight, 'fusion smoothing', 1, 1000)
    return fsum(1 / (base + rank) for rank in votes)


def ordered(offers):
    return sorted(offers, key=lambda entry:(-entry.score, entry.record.key))
