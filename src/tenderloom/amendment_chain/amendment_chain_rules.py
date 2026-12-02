from dataclasses import dataclass

from ..model import ContractError, identifier, integer, mapping, sequence, strings
from .contracts import ItemAssessment


@dataclass(frozen=True, order=True)
class Erratum:
    priority: int
    issued: int
    revision: int
    label: str
    replaces: tuple
    properties: tuple


def settings(config):
    amendments = sequence(config.get('addenda', []),'addenda register',100)
    ids = set()
    table = []
    for record in amendments:
        row = mapping(record,'amendment')
        label = identifier(row.get('id'),'amendment number')
        if label in ids:
            raise ContractError('DUPLICATE_AMENDMENT_NUMBER')
        ids.add(label)
        change = Erratum(integer(row.get('precedence',1),'precedence',1,30),integer(row.get('issued'),'issue time'),
                         integer(row.get('revision'),'document revision',1),label,
                         strings(row.get('replaces', []),'affected addenda'),strings(row.get('lots',[]),'lots'))
        table.append(change)
    for doc in table:
        if doc.label in doc.replaces or any(label not in ids for label in doc.replaces):
            raise ContractError('AMENDMENT_LINK_INCONSISTENT')
    for doc in table:
        visited = set()
        frontier = list(doc.replaces)
        while frontier:
            node = frontier.pop()
            if node==doc.label:
                raise ContractError('AMENDMENT_CYCLE')
            if node not in visited:
                visited.add(node)
                frontier.extend(next(item.replaces for item in table if item.label==node))
    return tuple(sorted(table,reverse=True))


def winners(editions, product, at):
    affected, heads = set(), {}
    for document in editions:
        if document.issued>at or document.properties and product not in document.properties:
            continue
        if document.label in affected:
            affected.update(document.replaces)
            continue
        heads[document.label] = document
        affected.update(document.replaces)
    for departed in affected:
        heads.pop(departed,None)
    return heads


def proof_of_release(raw, period):
    notices = sequence(raw,'publication seals',35)
    releases = []
    for entry in notices:
        seal = mapping(entry,'publication seal')
        signed = integer(seal.get('signed_at'),'signed time')
        opens = integer(seal.get('publish_at'),'publication time')
        if signed>opens:
            raise ContractError('UNSIGNED_PUBLICATION')
        if opens>period:
            continue
        original = identifier(seal.get('number'),'public reference number')
        generation = integer(seal.get('revision'),'approved revision',1)
        state = seal.get('withdrawn') is not True
        next_ticket = (opens,generation,not state,original)
        releases.append(next_ticket)
    return max(releases) if releases else None


def scope_for_portal(request, attributes):
    places = sequence(attributes.get('eligible_countries',[]),'filing territories',25)
    territory = request.facets.get('country')
    score_mode = attributes.get('prequalification',False)
    verified_operator = 'prequalified' in request.roles
    if territory and places and territory not in places:
        return 'BID_TERRITORY_DIFFERENT'
    if score_mode and not verified_operator:
        return 'PREQUALIFICATION_REQUIRED'
    return ''


def replaced_line(attributes, request):
    notices = sequence(attributes.get('clarification_spans',[]),'clarification spans',30)
    topic = request.facets.get('topic')
    if topic is None:
        return None
    for group in notices:
        declaration = mapping(group,'clarification subject')
        if declaration.get('applies_to') == topic:
            return declaration.get('section')
    return None


def check(row, request, registry, cohort):
    fields = row['attributes']
    amendment = fields.get('amendment')
    if not amendment:
        return ItemAssessment(details={'disclosure':'published_base_terms'})
    category = request.facets.get('lot')
    active = winners(registry,category,request.at)
    item = active.get(amendment)
    if item is None or item.revision!=row['revision']:
        return ItemAssessment.refuse('ADDENDUM_NOT_APPLICABLE')
    issue = scope_for_portal(request,fields)
    if issue:
        return ItemAssessment.refuse(issue)
    seal = proof_of_release(fields.get('release_seals',[]),request.at)
    if 'release_seals' in fields and (seal is None or seal[1]!=row['revision'] or seal[2]):
        return ItemAssessment.refuse('RELEASE_SEAL_INACTIVE')
    scope = fields.get('question_contract')
    if scope and request.facets.get('topic') not in (None,scope):
        return ItemAssessment.refuse('QUESTION_SCOPE_MISMATCH')
    return ItemAssessment(1+min(.2,.02*item.priority),{'disclosure':'live_addendum','amendment':item.label,
                                                     'precedence':item.priority,'public_notice':seal[3] if seal else item.label,'clause_section':replaced_line(fields,request)})
