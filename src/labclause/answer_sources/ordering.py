from dataclasses import replace
from ..domain import integer, number, terms
from .contracts import Selection


def qualifies(hit, fraction, words_min):
    excerpt_proof = hit.excerpt_proof
    left, right = excerpt_proof.get('start'), excerpt_proof.get('end')
    quote = excerpt_proof.get('quote')
    if type(left) is not int or type(right) is not int or not isinstance(quote,str):
        return False
    if not (0 <= left < right <= len(hit.record.text) and hit.record.text[left:right] == quote):
        return False
    return excerpt_proof.get('coverage', 0) >= fraction and len(terms(quote)) >= words_min


def choose(query, offers, source, tune, config):
    required = number(config.get('citation_coverage', .34), 'citation coverage', 0, 1)
    min_words = integer(config.get('min_quote_terms', 3), 'citation words', 1, 80)
    shortlisted = []
    phrases = set()
    max_quotes = min(query.limit, integer(config.get('max_citations', 3), 'citation count', 1, 6))
    for hit in sorted(offers,key=lambda entry:(-entry.excerpt_proof.get('coverage',0), -entry.score, entry.record.key)):
        if not qualifies(hit, required, min_words):
            continue
        normalized = terms(hit.excerpt_proof['quote'])
        if normalized in phrases:
            continue
        phrases.add(normalized)
        authority = hit.record.manual_metadata.get('authority', 'published-procedure')
        supporting = hit.excerpt_proof | {'document_authority':authority,'revision':hit.record.updated,
                                  'document_key':hit.record.key,'edition':source.manual_release.generation}
        shortlisted.append(replace(hit, excerpt_proof=supporting))
        if len(shortlisted) == max_quotes:
            break
    if not shortlisted:
        return Selection.absent('not-enough-current-evidence', examined=len(offers))
    return Selection(tuple(shortlisted), {'citation_count':len(shortlisted),'method':'extractive'})


def decision_metrics(query, selected, tuning):
    unique_terms = set()
    delimiters = []
    for item in selected.cited_sections:
        unique_terms.update(item.excerpt_proof['matched'])
        delimiters.append(item.excerpt_proof['end']-item.excerpt_proof['start'])
    remaining = sorted(set(query.procedure_terms) - unique_terms)
    return {'term_gaps':remaining, 'quote_chars':sum(delimiters),
            'shortest_quote':min(delimiters,default=None),'supported_all_terms':not remaining}




def final_policy(query, chosen):
    from dataclasses import replace

    floor = query.question_scope.get('minimum_revision',0)
    remaining = query.question_scope.get('maximum_quote_total',2400)
    selected = []
    suppressed = []
    for reading in chosen.cited_sections:
        span = reading.excerpt_proof
        size = span['end']-span['start']
        if reading.record.updated < floor:
            suppressed.append('procedure-edition-too-old')
        elif size > remaining:
            suppressed.append('quotation-budget-exceeded')
        else:
            remaining -= size
            selected.append(reading)
    cause = chosen.cause if selected or not chosen.cited_sections else 'selected-citations-outside-requested-scope'
    markers = chosen.answer_evidence | {'allowed_quotes':len(selected),'quote_characters_remaining':remaining,
                                 'removed_citation_count':len(suppressed),'removal_reasons':sorted(set(suppressed))}
    return replace(chosen,cited_sections=tuple(selected),cause=cause,answer_evidence=markers)
