from dataclasses import dataclass
from ..domain import InputError, integer, terms, wording
from .contracts import Instruction, identifier, percentage


@dataclass(frozen=True)
class Citation:
    paragraph: str
    revision: int
    range_start: int
    range_end: int
    quotation: str

    @classmethod
    def from_hit(cls, answer_evidence):
        record = answer_evidence.record
        ref = identifier(record, 'section')
        quote = answer_evidence.excerpt_proof.get('quote')
        start = answer_evidence.excerpt_proof.get('start')
        stop = answer_evidence.excerpt_proof.get('end')
        if not ref or type(start) is not int or type(stop) is not int or record.text[start:stop] != quote:
            raise InputError('document citation could not be verified')
        return cls(ref, record.updated, start, stop, quote)


def issue(query, selection):
    citations = []
    covered = set()
    if 'referent-needs-clarification' in query.reference_notes and not query.procedure_terms:
        return Instruction.manual('ask-for-laboratory-procedure')
    for hit in selection.cited_sections:
        try:
            entry = Citation.from_hit(hit)
        except InputError:
            continue
        admitted_span = hit.excerpt_proof.get('edition')
        if type(admitted_span) is not int or admitted_span < 1:
            continue
        covered.update(hit.excerpt_proof.get('matched', []))
        citations.append({'id':hit.record.key, 'section':entry.paragraph, 'updated':entry.revision,
                          'start':entry.range_start, 'end':entry.range_end, 'quotation':entry.quotation,'edition':admitted_span})
    if not citations:
        return Instruction.manual('no-authorized-current-paragraph')
    summary = ' '.join(item['quotation'] for item in citations)
    anchor = selection.cited_sections[0].record.label if citations[0]['id']==selection.cited_sections[0].record.key else ''
    return Instruction('answer-with-current-procedure', tuple(citations), ('confirm-bench-signoff',), anchor,
                       {'answer':summary,'term_coverage':percentage(len(covered),len(set(query.procedure_terms)))})


def checks_for(instruction):
    coverage = {}
    previous = {}
    for snippet in sorted(instruction.items,key=lambda item:(item['id'],item['start'])):
        key = snippet['id']
        lower = snippet['start']
        upper = snippet['end']
        prior = previous.get(key,0)
        usable = max(0,upper-max(lower,prior))
        coverage[key] = coverage.get(key,0)+usable
        previous[key] = max(upper,prior)
    return {'document_count':len(coverage),'cited_characters':sum(coverage.values()),
            'checked_ranges':sum(item['end']>item['start'] for item in instruction.items)}




def ops_check(brief, items):
    minimum = brief.get('minimum_revision',0)
    budget = brief.get('maximum_quote_total',2400)
    checked = []
    for entry in items:
        units = entry['end']-entry['start']
        if entry['updated'] >= minimum and units <= budget:
            checked.append({'section':entry['section'],'revision':entry['updated'],'characters':units})
            budget -= units
    return {'approved_answer_sections':checked,'quote_budget_remaining':budget,
            'request_reference':brief.get('request_reference','')}
