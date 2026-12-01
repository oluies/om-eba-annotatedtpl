"""The PAY 4.2 vocabulary in the shape OpenMetadata 2.1 actually accepts.

    uv run source/gen_om_ontology.py --out source/om-ontology.ttl

Then, against a running 2.1 server - this part is by hand, see the chain below:

    POST /api/v1/ontologies                       {name, iri, namespace}
    POST /api/v1/ontologies/{id}/imports/preview  {format, fileName, data}
    POST /api/v1/ontologyChangeSets               the preview's changeSet
    POST /api/v1/ontologyEditLocks/acquire?sessionId=...
    POST /api/v1/ontologyChangeSets/{id}/apply    {lease: {sessionId, version}}
    POST /api/v1/ontologies/{id}/releases         {expectedWorkingRevision, versionBump}
    PUT  /api/v1/ontologies/{id}/activation       {releaseId, expectedActivationRevision}

What the shape has to be, measured against 2.1.1 rather than read in the docs:

**`skos:broader`, never `skos:inScheme`.** A projection using concept schemes and
`inScheme` previews as 71 concepts and 71 relations and then stores **none of the
relations** - the concepts arrive flat and a member's domain is lost. `/v1/relationshipTypes`
lists twelve relations and `inScheme` is not among them; `broader` is. With `broader` all 75
survive and are queryable.

That matters here more than anywhere: a member code is unique only inside its domain.
`qx2010` is `Domestic` in `GA` and `Acquired` in `qPY`, and without the parent the two are
indistinguishable - the trap 02-agent-instructions.md warns about twice.

**Three things are dropped on import, so they are not emitted.** `skos:altLabel` (0 of 1
survived), `om:relatedTo` (14 of 14 skipped as UNSUPPORTED_ANNOTATION, despite being a
registered relationship type), and anything typed with a class of our own - every
`rdf:type` to a `dpm:` class came back UNSUPPORTED_STRUCTURE. So the misspelling the pack
preserves deliberately, `Card funtion in payment`, cannot be carried into OpenMetadata as
an alternative label; only the corrected spelling goes in.

**`skos:notation` is stored and queryable but absent from the SKOS export.** The Turtle
export has it, wrapped in `owl:Axiom` reification with the server's own release ids - 320
triples in came back as 3062. The usable way out is SPARQL, not export.

**The whole structural graph has no home here.** Datapoints, rows, columns, variants and
dimensions-as-properties are rejected outright: a full DPM graph of 60092 triples previewed
as 54 accepted and 60038 skipped. None of the twelve relationship types expresses a
dimensional breakdown. That part needs a triplestore.

And the feature is API-only in practice in 2.1.1: `/governance/ontology` is a route in the
frontend, but there is no ontology search index - `index=ontology` is rejected with HTTP 400
- and the page lists from search, so it shows nothing. SPARQL at
`/v1/ontologies/{id}/sparql` works with RDF storage disabled; the catalog-wide playground at
`/governance/sparql` answers 503 without Fuseki.

Reads the committed glossary tables, so it needs neither the DPM download nor a server.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, SKOS

HERE = Path(__file__).resolve().parent
GLOSSARY = HERE.parent / "03-glossary"
OUT = HERE / "om-ontology.ttl"

# Must be a namespace the publisher controls; it is what the concept IRIs are minted under
# and what the ontology's `namespace` field has to match on creation.
NS = Namespace("https://data.fi.se/id/eba/pay/4.2/")

# The layout misspells one dimension. The pack's rule is corrected spelling in prose and
# verbatim kept as a synonym - but import drops skos:altLabel, so only the correction can
# travel. tests/test_om_ontology.py pins this so it is a decision and not an oversight.
CORRECTED = {"Card funtion in payment": "Card function in payment"}

RE_DIMENSION = re.compile(r"^\|\s*`(?P<code>[^`]+)`\s*\|\s*(?P<label>[^|]+?)\s*\|\s*`(?P<domain>[^`]+)`\s*\|")
RE_METRIC = re.compile(r"^\|\s*`(?P<code>[^`]+)`\s*\|\s*(?P<label>[^|]+?)\s*\|\s*(?P<unit>[^|]+?)\s*\|")
RE_DOMAIN = re.compile(r"^##\s+Domain\s+`(?P<code>[^`]+)`\s*[—-]\s*(?P<label>.+?)\s*$")
RE_MEMBER = re.compile(r"^\|\s*`(?P<code>[^`]+)`\s*\|\s*(?P<label>[^|]+?)\s*\|")


@dataclass(frozen=True)
class Concept:
    iri: URIRef
    label: str
    notation: str | None
    broader: URIRef | None


def rows(text: str, pattern: re.Pattern[str]) -> Iterator[re.Match[str]]:
    for line in text.splitlines():
        if m := pattern.match(line):
            yield m


def domains_and_members(text: str) -> Iterator[tuple[str, str, str | None, str | None]]:
    """(code, label, member-of-domain, kind) walking the '## Domain `X` - Label' sections."""
    domain: str | None = None
    for line in text.splitlines():
        if head := RE_DOMAIN.match(line):
            domain = head["code"]
            yield head["code"], head["label"], None, "domain"
        elif domain and (m := RE_MEMBER.match(line)):
            yield m["code"], m["label"], domain, "member"


def concepts(glossary: Path) -> list[Concept]:
    """Three roots, then the domains under one of them and everything else under its own.

    The roots exist so the tree has a top. Without them a reader opening the ontology gets
    six disconnected trees and no way to tell a domain from an axis.
    """
    roots = {
        "domains": Concept(NS["top/domains"], "PAY 4.2 domains", None, None),
        "dimensions": Concept(NS["top/dimensions"], "PAY 4.2 dimensions", None, None),
        "metrics": Concept(NS["top/metrics"], "PAY 4.2 metrics", None, None),
    }
    out = list(roots.values())

    for code, label, domain, kind in domains_and_members(
        (glossary / "domains-and-members.md").read_text(encoding="utf-8")
    ):
        if kind == "domain":
            out.append(Concept(NS[f"domain/{code}"], label, code, roots["domains"].iri))
        else:
            out.append(Concept(NS[f"member/{domain}-{code}"], label, code, NS[f"domain/{domain}"]))

    for m in rows((glossary / "dimensions.md").read_text(encoding="utf-8"), RE_DIMENSION):
        label = CORRECTED.get(m["label"], m["label"])
        out.append(Concept(NS[f"dimension/{m['code']}"], label, m["code"], roots["dimensions"].iri))

    for m in rows((glossary / "metrics.md").read_text(encoding="utf-8"), RE_METRIC):
        out.append(Concept(NS[f"metric/{m['code']}"], m["label"], m["code"], roots["metrics"].iri))

    return out


def graph(items: Sequence[Concept]) -> Graph:
    g = Graph()
    g.bind("skos", SKOS)
    g.bind("pay", NS)
    for c in items:
        g.add((c.iri, RDF.type, SKOS.Concept))
        g.add((c.iri, SKOS.prefLabel, Literal(c.label, lang="en")))
        if c.notation:
            g.add((c.iri, SKOS.notation, Literal(c.notation)))
        if c.broader is not None:
            g.add((c.iri, SKOS.broader, c.broader))
    return g


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()

    items = concepts(GLOSSARY)
    g = graph(items)
    g.serialize(destination=args.out, format="turtle")

    kinds = {
        "roots": sum(1 for c in items if c.broader is None),
        "domains": sum(1 for c in items if "/domain/" in str(c.iri)),
        "members": sum(1 for c in items if "/member/" in str(c.iri)),
        "dimensions": sum(1 for c in items if "/dimension/" in str(c.iri)),
        "metrics": sum(1 for c in items if "/metric/" in str(c.iri)),
    }
    print(f"wrote {args.out.relative_to(HERE.parent)}: {len(items)} concepts, {len(g)} triples")
    print("  " + "  ".join(f"{k} {v}" for k, v in kinds.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
