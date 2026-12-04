"""Export the plugin's local ontology to open standards: SKOS JSON-LD and RDF Turtle (O8, stdlib only).

Every exported text field passes through `store.redact_local` so secret-looking values never leak into export files.
Symmetric relations (`same_as`, `conflicts_with`, `related_to`) are emitted on both endpoints, and SKOS predicates
are deduplicated per subject.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Dict, List, Set, Tuple

from . import onto as O
from .store import redact_local

NS_NIOWL = 'https://niowl.local/ontology#'
NS_SKOS = 'http://www.w3.org/2004/02/skos/core#'
NS_PROV = 'http://www.w3.org/ns/prov#'
NS_DCT = 'http://purl.org/dc/terms/'
NS_RDFS = 'http://www.w3.org/2000/01/rdf-schema#'
NS_XSD = 'http://www.w3.org/2001/XMLSchema#'

_SKOS_MAP = {
    'is_a': 'skos:broader',
    'part_of': 'skos:broader',
    'same_as': 'skos:exactMatch',
    'uses': 'skos:related',
    'causes': 'skos:related',
    'fixes': 'skos:related',
    'conflicts_with': None,          # only niowl:conflicts_with: skos:related must stay disjoint from skos:broader
    'related_to': 'skos:related',
}


def _redact(text: Any) -> str:
    return redact_local(str(text or ''))[0]


def _ld_time(iso: str) -> Dict[str, str]:
    """A typed date for JSON-LD (xsd:dateTime), not a plain string."""
    return {'@value': iso, '@type': 'xsd:dateTime'}


def _ttl_time(iso: str) -> str:
    return f'"{iso}"^^xsd:dateTime'


def _activity(k: Dict[str, Any]) -> Tuple[str, str]:
    """(prov:Activity IRI, label) of a concept proposed by an engine; ('', '') without one. One proposal run (job id in
    prov) = one Activity; without a job id, one Activity per engine."""
    prov = k.get('prov') or {}
    src = str(prov.get('engine') or prov.get('model') or '')
    if not src:
        return '', ''
    key = str(prov.get('job') or '') or hashlib.sha1(src.encode('utf-8', 'surrogatepass')).hexdigest()[:12]
    return f'niowl:activity_{_slug(key)}', _redact(src)


def _slug(cid: str) -> str:
    clean = re.sub(r'[^A-Za-z0-9_-]', '_', str(cid or ''))
    if not clean or clean.startswith('-'):
        clean = 'c_' + clean.lstrip('-')
    return clean


def _iso_utc(ts: Any) -> str:
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return ''


def _collect(store, approved_only: bool) -> Dict[str, Any]:
    with store._tx() as db:
        has_onto = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='onto_concept'").fetchone())
    if not has_onto:
        s = O.schema()
        return {'concepts': [], 'relations': [], 'schema': s,
                'symmetric': {r['id'] for r in s.get('relations') or () if r.get('symmetric')}}
    data = O.listing(store)
    allowed = {O.APPROVED} if approved_only else {O.APPROVED, O.PROPOSED}
    concepts = [k for k in data['concepts'] if k['status'] in allowed]
    ids = {k['id'] for k in concepts}
    relations = [r for r in data['relations'] if r['status'] in allowed and r['source'] in ids and r['target'] in ids]
    symmetric = {r['id'] for r in (data['schema'].get('relations') or ()) if r.get('symmetric')}
    return {'concepts': concepts, 'relations': relations, 'schema': data['schema'], 'symmetric': symmetric}


def _outgoing(d: Dict[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    """{concept_id: [(rtype, target_id)]} with symmetric relations present on both endpoints."""
    out: Dict[str, List[Tuple[str, str]]] = {}
    for r in d['relations']:
        out.setdefault(r['source'], []).append((r['type'], r['target']))
        if r['type'] in d['symmetric']:
            out.setdefault(r['target'], []).append((r['type'], r['source']))
    return out


def export_jsonld(store, *, approved_only: bool = True) -> Dict[str, Any]:
    """Export the local ontology as redacted SKOS + PROV-O JSON-LD."""
    d = _collect(store, approved_only)
    outgoing = _outgoing(d)

    graph: List[Dict[str, Any]] = [{
        '@id': 'niowl:scheme',
        '@type': 'skos:ConceptScheme',
        'dct:title': 'NiOwl Ontology',
        'niowl:schemaVersion': int(d['schema'].get('version') or 1),
        'dct:created': _ld_time(_iso_utc(time.time())),
    }]
    activities: Dict[str, Dict[str, Any]] = {}
    for k in d['concepts']:
        node: Dict[str, Any] = {
            '@id': f"niowl:{_slug(k['id'])}",
            '@type': ['skos:Concept', f"niowl:Class_{_slug(k['class'])}"],
            'skos:inScheme': {'@id': 'niowl:scheme'},
            'skos:prefLabel': _redact(k['label']),
            'niowl:class': k['class'],
            'niowl:status': k['status'],
            'niowl:evidenceCount': len(k.get('evidence') or ()),
        }
        if k.get('definition'):
            node['skos:definition'] = _redact(k['definition'])
        syns = [_redact(s) for s in k.get('synonyms') or () if str(s).strip()]
        if syns:
            node['skos:altLabel'] = syns
        created_iso = _iso_utc(k.get('created')) if k.get('created') else ''
        if created_iso:
            node['dct:created'] = _ld_time(created_iso)
        approved_iso = _iso_utc(k.get('approved_at')) if k.get('approved_at') else ''
        if approved_iso:
            node['prov:generatedAtTime'] = _ld_time(approved_iso)
        iri, label = _activity(k)
        if iri:
            node['prov:wasGeneratedBy'] = {'@id': iri}
            activities.setdefault(iri, {'@id': iri, '@type': 'prov:Activity', 'rdfs:label': label})
        seen: Set[Tuple[str, str]] = set()
        for rtype, target_id in outgoing.get(k['id'], ()):
            target_uri = f"niowl:{_slug(target_id)}"
            for pred in (_SKOS_MAP.get(rtype, 'skos:related'), f"niowl:{_slug(rtype)}"):
                if pred and (pred, target_uri) not in seen:
                    seen.add((pred, target_uri))
                    node.setdefault(pred, []).append({'@id': target_uri})
        graph.append(node)
    graph.extend(activities.values())

    return {
        '@context': {
            'skos': NS_SKOS,
            'prov': NS_PROV,
            'dct': NS_DCT,
            'rdfs': NS_RDFS,
            'xsd': NS_XSD,
            'niowl': NS_NIOWL,
        },
        '@graph': graph,
    }


def _ttl_str(text: Any) -> str:
    s = _redact(text)
    out = []
    for ch in s:
        code = ord(ch)
        if ch == '\\':
            out.append('\\\\')
        elif ch == '"':
            out.append('\\"')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif code < 0x20 or code == 0x7F:
            out.append(f'\\u{code:04x}')
        else:
            out.append(ch)
    return '"' + ''.join(out) + '"'


def export_turtle(store, *, approved_only: bool = True) -> str:
    """Export the local ontology as redacted RDF Turtle (SKOS + PROV-O)."""
    d = _collect(store, approved_only)
    outgoing = _outgoing(d)

    lines = [
        f'@prefix skos: <{NS_SKOS}> .',
        f'@prefix prov: <{NS_PROV}> .',
        f'@prefix dct: <{NS_DCT}> .',
        f'@prefix rdfs: <{NS_RDFS}> .',
        f'@prefix xsd: <{NS_XSD}> .',
        f'@prefix niowl: <{NS_NIOWL}> .',
        '',
        'niowl:scheme a skos:ConceptScheme ;',
        '    dct:title "NiOwl Ontology" ;',
        f'    niowl:schemaVersion {int(d["schema"].get("version") or 1)} ;',
        f'    dct:created {_ttl_time(_iso_utc(time.time()))} .',
        '',
    ]
    activities: Dict[str, str] = {}
    for k in d['concepts']:
        subj = f"niowl:{_slug(k['id'])}"
        preds = [
            f"a skos:Concept, niowl:Class_{_slug(k['class'])}",
            'skos:inScheme niowl:scheme',
            f"skos:prefLabel {_ttl_str(k['label'])}",
            f"niowl:class {_ttl_str(k['class'])}",
            f"niowl:status {_ttl_str(k['status'])}",
            f"niowl:evidenceCount {len(k.get('evidence') or ())}",
        ]
        if k.get('definition'):
            preds.append(f"skos:definition {_ttl_str(k['definition'])}")
        for s in k.get('synonyms') or ():
            if str(s).strip():
                preds.append(f"skos:altLabel {_ttl_str(s)}")
        created_iso = _iso_utc(k.get('created')) if k.get('created') else ''
        if created_iso:
            preds.append(f"dct:created {_ttl_time(created_iso)}")
        approved_iso = _iso_utc(k.get('approved_at')) if k.get('approved_at') else ''
        if approved_iso:
            preds.append(f"prov:generatedAtTime {_ttl_time(approved_iso)}")
        iri, label = _activity(k)
        if iri:
            preds.append(f"prov:wasGeneratedBy {iri}")
            activities.setdefault(iri, label)
        seen: Set[Tuple[str, str]] = set()
        for rtype, target_id in outgoing.get(k['id'], ()):
            target = f"niowl:{_slug(target_id)}"
            for pred in (_SKOS_MAP.get(rtype, 'skos:related'), f"niowl:{_slug(rtype)}"):
                if pred and (pred, target) not in seen:
                    seen.add((pred, target))
                    preds.append(f'{pred} {target}')
        lines.append(subj + ' ' + ' ;\n    '.join(preds) + ' .')
        lines.append('')
    for iri, label in activities.items():
        lines.append(f'{iri} a prov:Activity ;\n    rdfs:label {_ttl_str(label)} .')
        lines.append('')
    return '\n'.join(lines)


def export_text(store, fmt: str = 'jsonld', *, approved_only: bool = True) -> tuple:
    """(content, media_type, ext) for the local page download route."""
    f = str(fmt or 'jsonld').strip().lower()
    if f in ('ttl', 'turtle'):
        return export_turtle(store, approved_only=approved_only), 'text/turtle; charset=utf-8', 'ttl'
    if f in ('jsonld', 'json-ld', 'json'):
        return (json.dumps(export_jsonld(store, approved_only=approved_only), ensure_ascii=False, indent=2),
                'application/ld+json; charset=utf-8', 'jsonld')
    raise O.OntoError(400, 'Unknown export format (choose jsonld or turtle).')
