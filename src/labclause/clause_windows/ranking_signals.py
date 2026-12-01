import re
from math import sqrt
from ..domain import integer, terms
from .contracts import Evidence, Lexicon


SPLIT = re.compile(r'[^\n。！？.!?]+(?:[。！？.!?]+|(?=\n|$))')


def passages(text, ceiling):
    for match in SPLIT.finditer(text):
        value = match.group()
        start = match.start() + len(value) - len(value.lstrip())
        end = match.end() - len(value) + len(value.rstrip())
        if start < end:
            yield start, min(start + ceiling, end)


def section_match(record, query, limit):
    title = set(Lexicon.build(record).labels)
    candidates = []
    for begin, stop in passages(record.text, limit):
        selection = record.text[begin:stop]
        body = set(terms(selection))
        found = query & body
        if not found:
            continue
        score = (len(found)*2 + .35*len(title & query)) / sqrt(max(1, len(body)))
        candidates.append((score, -begin, stop, found))
    if candidates:
        confidence, start, end, words = max(candidates, key=lambda item:(item[0],item[1]))
        return confidence, -start, end, words
    return None


def search(query, source, config):
    extract = integer(config.get('max_passage_chars', 230), 'passage limit', 40, 400)
    demanded = set(query.procedure_terms)
    if not demanded:
        return []
    result = []
    for record in source.records:
        section = section_match(record, demanded, extract)
        if section is None:
            continue
        strength, first, last, hits = section
        result.append(Evidence('bounded-passage', strength, {'quote':record.text[first:last],
                               'start':first, 'end':last,'matched':sorted(hits),
                               'coverage':len(hits)/len(demanded)}).offer(record))
    return result


def inspect_recall(query, source, options):
    width = integer(options.get('max_passage_chars', 230), 'passage limit',40,400)
    possible = set(query.procedure_terms)
    cover = {}
    clipped = 0
    spans = 0
    for record in source.records:
        for start, stop in passages(record.text,width):
            raw = record.text[start:stop]
            spans += 1
            clipped += len(raw)==width
            for token in possible & set(terms(raw)):
                cover[token] = cover.get(token,0)+1
    return {'scored_paragraphs':spans,'clipped':clipped,
            'paragraph_hits_by_term':cover,'unknown':sorted(possible-set(cover))}


def inspection_depth(release, sample):
    terms_in_query = set(sample.procedure_terms)
    matched_paragraphs = {}
    nearest = []
    for item in release.records:
        finding = section_match(item,terms_in_query,170)
        if finding is None:
            continue
        strength, left, right, words = finding
        near = len(words)==len(terms_in_query)
        matched_paragraphs[item.group] = matched_paragraphs.get(item.group,0)+1
        if near:
            nearest.append(right-left)
    return {'paragraph_sources_by_work_area':matched_paragraphs,
            'minimum_full_span':min(nearest,default=None),'exact_paragraph_covers':len(nearest)}
