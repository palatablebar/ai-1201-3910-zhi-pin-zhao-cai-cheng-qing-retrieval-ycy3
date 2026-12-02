from dataclasses import dataclass
from hashlib import sha256

from ..model import integer, number
from .contracts import canonical_order, render


@dataclass(frozen=True)
class CitationPolicy:
    min_passage: float
    budget: int
    per_doc: int
    requested_characters: int
    minimum_matches: int


def configure(rule):
    params = rule.settings
    return CitationPolicy(number(params.get('min_passage', .08), 'min passage'),
                          integer(params.get('character_budget', 420), 'character budget', 16, 2400),
                          integer(params.get('per_document', 1), 'per_document', 1, 4),
                          integer(params.get('maximum_quote',240),'maximum quote',16,2400),
                          integer(params.get('minimum_overlap',0),'minimum overlap',0,50))


def claim(row, evidence, current):
    if evidence.get('type') != 'passage':
        return None
    begin, end = evidence['begin'], evidence['end']
    if begin < 0 or begin >= end or end > len(row['body']):
        return None
    fragment = row['body'][begin:end]
    return {'document': row['key'], 'revision': row['revision'], 'version': current,
            'start': begin, 'end': end, 'quote': fragment, 'digest': sha256(fragment.encode()).hexdigest()}


def source_coverage(citations):
    usage = {}
    for quote in citations:
        identity = (quote['document'],quote['revision'])
        record = usage.setdefault(identity, {'id':identity[0],'revision':identity[1], 'used_spans':0,'characters':0})
        record['used_spans'] += 1
        record['characters'] += quote['end']-quote['start']
    return sorted(usage.values(),key=lambda found:(found['id'],found['revision']))


def accept_quote(piece, remaining, rule):
    return (piece.get('match',0)>=rule.min_passage and piece.get('matched_terms',0)>=rule.minimum_matches
            and piece.get('end',0)-piece.get('begin',0)<= min(remaining,rule.requested_characters))


def omitted_reason(item, usage, budget, rule):
    anchors = [crumb for crumb in item.evidence if crumb.get('type')=='passage']
    if not anchors:
        return 'NO_PASSAGE_TRACE'
    if len(usage) >= rule.per_doc:
        return 'CITATION_COUNT_LIMIT'
    if budget < 16:
        return 'REMAINING_BUDGET_LIMIT'
    if not any(accept_quote(crumb,budget,rule) for crumb in anchors):
        return 'INSUFFICIENT_PASSAGE_SUPPORT'
    return 'DUPLICATE_OR_INVALID_PASSAGE'


def citation_focus(quotes):
    if not quotes:
        return {'first_document':None,'distinct_revisions':0,'retained_characters':0,'integrity':None}
    revisions = {(line['document'],line['revision']) for line in quotes}
    stream = sha256()
    for quote in quotes:
        context = f"{quote['document']}:{quote['revision']}:{quote['start']}:{quote['end']}:{quote['digest']}"
        stream.update(context.encode())
        stream.update(b'\x00')
    return {'first_document':quotes[0]['document'],'distinct_revisions':len(revisions),
            'retained_characters':sum(len(line['quote']) for line in quotes),'integrity':stream.hexdigest()}


def decide(snapshot, request, cohort, pool, limit, rule, gate=None):
    citations, matches, emitted = [], [], set()
    remaining = rule.budget
    omitted = {}
    gate_rejected = 0
    gate_blocked_docs = []
    for hit in canonical_order(pool):
        if len(matches) >= limit:
            break
        maximum = rule.per_doc
        gate_blocked_here = False
        for piece in hit.evidence:
            if not maximum or not accept_quote(piece,remaining,rule):
                continue
            if gate is not None and not gate.allows(piece, hit.key):
                gate_rejected += 1
                gate_blocked_here = True
                continue
            result = claim(hit.row, piece, snapshot.version)
            if result is None or len(result['quote']) > remaining or result['digest'] in emitted:
                continue
            citations.append(result)
            emitted.add(result['digest'])
            remaining -= len(result['quote'])
            maximum -= 1
        if maximum < rule.per_doc:
            matches.append(render(hit))
        else:
            if (gate is not None and gate.active and gate_blocked_here
                    and gate.applies_to(hit.key)):
                cause = 'TIGHTENED_SUPPORT'
                gate_blocked_docs.append(hit.key)
            else:
                cause = omitted_reason(hit,(),remaining,rule)
            omitted[cause] = omitted.get(cause,0)+1
    rationale = 'EXTRACTED_WITH_CITATIONS' if citations else 'NO_VISIBLE_SUPPORT'
    result = {'items': matches, 'citations': citations, 'answer': '\n'.join(hit['quote'] for hit in citations),
            'decision': rationale, 'unused_characters': remaining, 'source_coverage':source_coverage(citations),
            'omitted_support': omitted, 'focus':citation_focus(citations)}
    if gate is not None:
        result['tightening'] = gate.report({'rejected_passages': gate_rejected,
                                            'blocked_documents': sorted(set(gate_blocked_docs))})
    return result
