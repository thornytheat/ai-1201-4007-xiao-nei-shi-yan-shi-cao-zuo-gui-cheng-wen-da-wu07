from dataclasses import dataclass
from typing import NamedTuple
from ..domain import InputError, integer, object_value, rows, terms, wording


class Expansion(NamedTuple):
    words: tuple[str, ...]
    reference_notes: tuple[str, ...]

    @classmethod
    def keep(cls, text, *errors):
        return cls(terms(text),errors)

    def extend(self, *additions):
        accepted = list(self.words)
        accepted.extend(additions)
        return self._replace(words=tuple(dict.fromkeys(accepted)))


@dataclass(frozen=True, order=True)
class Window:
    start: int
    stop: int

    @classmethod
    def parse(cls, submitted, label):
        bounds = rows(submitted,label,2)
        if len(bounds) != 2:
            raise InputError('both times required for '+label)
        mark = cls(*(integer(edge,label) for edge in bounds))
        if mark.stop <= mark.start:
            raise InputError('non-increasing times for '+label)
        return mark

    def overlap(self, counterpart):
        starts = self.start if self.start>counterpart.start else counterpart.start
        ends = counterpart.stop if self.stop>counterpart.stop else self.stop
        return max(ends-starts,0)

    def intersects(self, counterpart):
        return self.overlap(counterpart) != 0


def configured(frame, key):
    policy = frame.data.get('config',{})
    return object_value(policy.get(key,{}),key)



def cleaned_words(values, label):
    submitted = rows(values,label,24)
    return tuple(piece for term in submitted for piece in terms(wording(term,label,100)))


class QueryBudget(NamedTuple):
    raw_terms: int
    rewritten_terms: int
    regional: bool

    @classmethod
    def for_search(cls, release):
        options = configured(release,'query_budget')
        lower = integer(options.get('text_tokens',100),'source word limit',1,200)
        upper = integer(options.get('expanded_tokens',180),'expansion word limit',1,400)
        return cls(lower,upper,options.get('cross_zone',True) is not True)

    def enforce(self, synopsis, rewritten, parsed):
        if parsed > self.raw_terms:
            raise InputError('query has too many source terms')
        if self.rewritten_terms < len(rewritten.words):
            raise InputError('too many terms after applying rules')
        region = synopsis.question_scope.get('zone')
        if self.regional and region and ('zone:'+region) not in synopsis.actor.roles:
            raise InputError('search area is outside actor scope')


from ..domain import bounded_range, classified_labels, number, working_window


def operating_context(submitted):
    checked = dict(submitted)
    if 'purpose' in submitted:
        purpose = submitted['purpose']
        checked['purpose'] = wording(purpose, 'purpose', 80)
    if 'language' in submitted:
        language = submitted['language']
        checked['language'] = wording(language, 'language', 24)
    if 'zone' in submitted:
        zone = submitted['zone']
        checked['zone'] = wording(zone, 'zone', 64)
    if 'required_sections' in submitted:
        required_sections = submitted['required_sections']
        checked['required_sections'] = classified_labels(required_sections, 'required sections', 16)
    if 'minimum_revision' in submitted:
        minimum_revision = submitted['minimum_revision']
        checked['minimum_revision'] = integer(minimum_revision, 'minimum revision', 0, 4503599627370496)
    if 'maximum_quote_total' in submitted:
        maximum_quote_total = submitted['maximum_quote_total']
        checked['maximum_quote_total'] = integer(maximum_quote_total, 'maximum quote total', 1, 2400)
    if 'request_reference' in submitted:
        request_reference = submitted['request_reference']
        checked['request_reference'] = wording(request_reference, 'request reference', 96)
    return checked
