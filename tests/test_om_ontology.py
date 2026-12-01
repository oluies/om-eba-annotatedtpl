"""The vocabulary in the shape OpenMetadata accepts, and the one mistake that is silent.

A projection built on `skos:inScheme` imports cleanly - 71 concepts, 71 relations, nothing
skipped - and then stores none of the relations, so every member arrives without its
domain. Nothing fails; the data is just wrong in the one way that matters here, because a
member code is unique only inside its domain. So the tests assert `broader` and the absence
of `inScheme`, and they pin the codes that are ambiguous without a parent.

Pure: reads the generated Turtle, needs no server and no DPM download.
"""

import collections

import pytest
from gen_om_ontology import CORRECTED, concepts, graph
from rdflib import Graph, Namespace, URIRef
from rdflib.namespace import RDF, SKOS

from conftest import REPO

NS = Namespace("https://data.fi.se/id/eba/pay/4.2/")
OUT = REPO / "source" / "om-ontology.ttl"

# Five codes mean different things in different domains. Written out rather than derived,
# because a test that computes its own expectation asserts nothing - and the count matters:
# 02-agent-instructions.md names qx2010 as the example, which reads as though it were the
# only one. It is one of five.
AMBIGUOUS = {
    "qx2005": {("qPY", "Credit transfers"), ("qRP", "Reporting entity")},
    "qx2010": {("GA", "Domestic"), ("qPY", "Acquired")},
    "qx2011": {("GA", "European Economic Area (EEA)"), ("qPY", "Issued")},
    "qx2012": {("GA", "Non-European Economic Area (EEA)"), ("qPY", "Direct debits")},
    "qx2028": {("qPY", "Initiated electronically"), ("qRP", "Payment initiation services provider")},
}


@pytest.fixture(scope="module")
def g() -> Graph:
    return Graph().parse(OUT, format="turtle")


def test_the_committed_file_is_what_the_generator_writes(g):
    """So the artefact and the generator cannot drift, the way the pack's own files cannot."""
    fresh = graph(concepts(REPO / "03-glossary"))
    assert set(fresh) == set(g), "re-running the generator would change source/om-ontology.ttl"


def test_the_shape(g):
    assert len(set(g.subjects(RDF.type, SKOS.Concept))) == 78
    counts = collections.Counter(str(s).removeprefix(str(NS)).split("/")[0] for s in g.subjects(RDF.type, SKOS.Concept))
    assert counts == {"top": 3, "domain": 4, "member": 54, "dimension": 14, "metric": 3}


def test_inScheme_is_never_used(g):
    """The silent failure. OpenMetadata 2.1 previews inScheme relations and stores none of
    them, and /v1/relationshipTypes does not list it. broader is what survives."""
    assert not list(g.triples((None, SKOS.inScheme, None)))
    assert len(list(g.triples((None, SKOS.broader, None)))) == 75


def test_only_the_three_roots_have_no_parent(g):
    orphans = {s for s in g.subjects(RDF.type, SKOS.Concept) if not list(g.objects(s, SKOS.broader))}
    assert orphans == {NS["top/domains"], NS["top/dimensions"], NS["top/metrics"]}


def test_every_member_hangs_under_its_own_domain(g):
    for member in (s for s in g.subjects(RDF.type, SKOS.Concept) if "/member/" in str(s)):
        parents = list(g.objects(member, SKOS.broader))
        assert len(parents) == 1, f"{member} has {len(parents)} parents"
        domain = str(member).removeprefix(str(NS))[len("member/") :].split("-")[0]
        assert parents[0] == NS[f"domain/{domain}"]


def test_an_ambiguous_code_is_resolved_by_its_parent(g):
    """What the projection exists for. Without the parent these are indistinguishable."""
    by_code: dict[str, set[tuple[str, str]]] = collections.defaultdict(set)
    for concept in g.subjects(RDF.type, SKOS.Concept):
        code = g.value(concept, SKOS.notation)
        parent = g.value(concept, SKOS.broader)
        if code is None or parent is None:
            continue
        if (domain := g.value(parent, SKOS.notation)) is not None:
            by_code[str(code)].add((str(domain), str(g.value(concept, SKOS.prefLabel))))
    duplicated = {code: pairs for code, pairs in by_code.items() if len(pairs) > 1}
    assert duplicated == AMBIGUOUS


def test_what_import_drops_is_not_emitted(g):
    """skos:altLabel survived 0 of 1 on import, and om:relatedTo 0 of 14 - rejected as an
    UNSUPPORTED_ANNOTATION despite being a registered relationship type. Emitting either
    would promise a reader something the server will not keep."""
    assert not list(g.triples((None, SKOS.altLabel, None)))
    assert not list(g.triples((None, URIRef("https://open-metadata.org/ontology/relatedTo"), None)))
    predicates = {str(p) for p in g.predicates()}
    assert predicates == {
        str(RDF.type),
        str(SKOS.prefLabel),
        str(SKOS.notation),
        str(SKOS.broader),
    }


def test_the_misspelling_cannot_travel_and_the_correction_does(g):
    """`Card funtion in payment` is the layout's own wording and the pack keeps it as a
    synonym. Import drops alternative labels, so only the correction goes in - a decision,
    pinned here rather than left to look like an oversight."""
    labels = {str(o) for o in g.objects(None, SKOS.prefLabel)}
    assert "Card function in payment" in labels
    assert "Card funtion in payment" not in labels
    assert CORRECTED == {"Card funtion in payment": "Card function in payment"}
