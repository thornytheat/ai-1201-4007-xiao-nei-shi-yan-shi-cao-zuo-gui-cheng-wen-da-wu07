from dataclasses import dataclass
from ..domain import InputError, integer, string_set, terms, wording
from .contracts import Expansion, cleaned_words, configured


@dataclass(frozen=True)
class FollowUp:
    markers: frozenset[str]
    alternative: tuple[str, ...]
    prohibit: frozenset[str]

    @classmethod
    def load(cls, config):
        defaults = ['it','that','this','what about','then','same']
        prompts = string_set(config.get('pronouns', defaults), 'follow-up markers')
        hints = cleaned_words(config.get('fallback_terms', []), 'fallback terms')
        stops = string_set(config.get('omit', ['please','what','about','and']), 'stop words')
        return cls(prompts, hints, stops)

    def is_followup(self, text, words):
        lowered = text.casefold().strip(' ?!。？')
        return any(lowered == mark or lowered.startswith(mark+' ') for mark in self.markers) or not words

    def apply(self, query, hint):
        context_terms = tuple(t for t in query.procedure_terms if t not in self.prohibit and t not in self.markers)
        if not self.is_followup(query.text, query.procedure_terms):
            return Expansion(context_terms, ())
        if query.session and hint:
            return Expansion(context_terms, ('conversation-anchor',)).extend(*terms(hint))
        return Expansion(context_terms, ('referent-needs-clarification',)).extend(*self.alternative)


def interpret(query, frame, hint):
    preferences = configured(frame, 'conversation')
    work = FollowUp.load(preferences)
    language = wording(query.question_scope.get('language', ''), 'language', 24).casefold()
    if language and not language.replace('-', '').isalnum():
        raise InputError('invalid language code')
    return work.apply(query, hint), query.question_scope | {'language': language}


def split_questions(text):
    current = []
    for symbol in text:
        if symbol in '?？\n':
            paragraph = ''.join(current).strip()
            if paragraph:
                yield paragraph
            current.clear()
        else:
            current.append(symbol)
    if current and ''.join(current).strip():
        yield ''.join(current).strip()


def dialogue_budget(query, work):
    parts = tuple(split_questions(query.text))
    terms_by_question = tuple(terms(question) for question in parts)
    accounted = set(query.procedure_terms)
    remaining = tuple(tuple(word for word in words if word not in accounted) for words in terms_by_question)
    anchor_required = any(work.is_followup(question, words) for question,words in zip(parts,terms_by_question))
    return {'question_count':len(parts),'parts':parts,'ignored_by_part':remaining,'context_required':anchor_required}


def diagnostics(query, frame):
    work = FollowUp.load(configured(frame, 'conversation'))
    output = dialogue_budget(query, work)
    maximum = configured(frame, 'conversation').get('max_questions', 3)
    limit = len(output['parts']) <= integer(maximum, 'max questions', 1, 12)
    language = query.question_scope.get('language','')
    return output | {'fits_question_budget':limit, 'language':language, 'turn':query.turn}
