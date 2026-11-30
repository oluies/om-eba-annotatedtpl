"""Swedish row labels for the PAY templates, from the guidelines' own annex 2.

    uv run source/fetch_gl_labels.py --out source/gl_labels.csv

The DPM is English, and its `Translation` and `Language` tables ship with 0 rows in every
release, so there is nothing to read there. For the frameworks that are an annex to an
Implementing Regulation, `fetch_its_labels.py` reads the regulation in all 24 languages
from CELLAR. PAY is not one of those: its templates are annex 2 to EBA/GL/2018/05, a
guideline, which the EBA publishes in 23 languages - as PDF only. There is no XLSX, XML,
CSV or XBRL of the annex, and no API; the reporting-framework packages carry no labels
but English.

So this reads the PDF. Which is worth doing rather than leaving the rows untranslated,
because the Swedish is the EBA's own published wording and not something anyone here
should be inventing.

**The join key is the row hierarchy, not a row code.** The annex numbers its rows
`1.3.1.2.6`; the DPM codes them `r0190`. Nothing connects the two directly. What connects
them is the path: collapse the DPM's abstract heading rows - the annex does not number
them - and the two trees are the same shape, so the annex's decimal path is the sequence
of sibling positions down to a row. Checked: for template A against Y_01.01 all 33
concrete rows match, with no annex code left over.

And the match is verified rather than assumed. Eleven of those rows name an RTS article in
the label itself - `(Art.13 RTS)`, `(art.13 i RTS)` - which is an independent key: it does
not depend on position. Every one agrees. A disagreement is a hard error here rather than
a warning, because a wrong Swedish label on a regulatory datapoint is worse than none.

Only template A is read so far. B through H need the same treatment, and C and D need the
2020 amendment read with it: that document adds fields in prose ("Två ytterligare datafält
... ska läggas till"), so the 2018 annex alone is not the current text for them.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import duckdb
import httpx
import pypdf

HERE = Path(__file__).resolve().parent
DPM_DB = HERE / "dpm2" / "dpm2_4_4.duckdb"
OUT = HERE / "gl_labels.csv"

SOURCE = "EBA/GL/2018/05"
PDF_SV = (
    "https://www.eba.europa.eu/sites/default/files/2024-09/"
    "767ddecf-75a1-4210-bf48-fc7d0950a7b4/"
    "Guidelines%20on%20fraud%20reporting%20%28EBA%20GL-2018-05%29_SV.pdf"
)

# Annex 2's templates against the DPM's. Only A is read so far; the rest are here because
# the mapping is the one piece of knowledge that is not derivable from either document.
TEMPLATES = {"A": "Y_01.01"}

# A row of the annex table: the decimal path, the label, then one or two X columns.
ROW = re.compile(r"^\s*(?P<code>\d+(?:\.\d+)*)\s+(?P<label>\S.*?)\s+X\s*(?:X\s*)?$")
SECTION = re.compile(r"^\s*(?P<letter>[A-H])-\s+Sammanst")
ARTICLE = re.compile(r"art\.?\s*(\d+)", re.IGNORECASE)

# Where the annex's wording is broader than the DPM's for the same row. Template A is
# titled for payment transactions generally while Y_01.01 is the credit-transfer instance,
# so its top row and the fraud-type headings under it say "betalningstransaktioner" where
# the DPM says "credit transfers". Both are each document's own wording for the same row;
# recorded rather than silently shipped as a translation of the other.
BROADER = {
    ("Y_01.01", "0010"): "annex 2 names this row for payment transactions generally; the DPM names the instrument"
}


@dataclass(frozen=True)
class Header:
    """One row of a template as the model holds it. A struct rather than a dict: the three
    fields are all read by position in the tree, and `object` values do not sort."""

    label: str
    parent: str | None
    order: int
    abstract: bool


@dataclass(frozen=True)
class Row:
    template: str
    row: str
    en: str
    sv: str
    annex_ref: str
    note: str


def pdf_text(path: Path) -> list[str]:
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(path).pages).splitlines()


def annex_rows(lines: Sequence[str], letter: str) -> dict[str, str]:
    """The annex's own `decimal path -> label` for one template.

    Bounded by the next template's heading rather than by line numbers, which move with
    every re-extraction.
    """
    starts = [i for i, line in enumerate(lines) if (m := SECTION.match(line)) and m["letter"] == letter]
    if not starts:
        raise SystemExit(f"no '{letter}- Sammanställning' heading in the PDF")
    after = [i for i, line in enumerate(lines) if i > starts[0] and SECTION.match(line)]
    found: dict[str, str] = {}
    for line in lines[starts[0] : after[0] if after else len(lines)]:
        if m := ROW.match(line):
            # The validation rules below the table repeat the codes in sums; they do not
            # end in an X column, so ROW does not match them.
            found.setdefault(m["code"], re.sub(r"\s+", " ", m["label"]).strip())
    return found


def dpm_rows(con: duckdb.DuckDBPyConnection, template: str) -> dict[str, Header]:
    rows = con.execute(
        """
        SELECT DISTINCT hv.Code AS code, hv.Label AS label, parent.Code AS parent,
               tvh."Order" AS ord, tvh.IsAbstract <> 0 AS abstract
        FROM   TableVersionHeader tvh
        JOIN   TableVersion tv ON tv.TableVID = tvh.TableVID
        JOIN   HeaderVersion hv ON hv.HeaderVID = tvh.HeaderVID
        JOIN   Header h ON h.HeaderID = tvh.HeaderID
        LEFT JOIN TableVersionHeader ptvh ON ptvh.TableVID = tvh.TableVID
                                         AND ptvh.HeaderID = tvh.ParentHeaderID
        LEFT JOIN HeaderVersion parent ON parent.HeaderVID = ptvh.HeaderVID
        WHERE  tv.Code = ? AND h.Direction = 'Y'
        ORDER BY tvh."Order"
        """,
        [template],
    ).fetchall()
    if not rows:
        raise SystemExit(f"no rows for {template} in {DPM_DB.name}")
    return {
        str(code): Header(
            label=str(label), parent=None if parent is None else str(parent), order=int(order), abstract=bool(abstract)
        )
        for code, label, parent, order, abstract in rows
    }


def decimal_paths(node: Mapping[str, Header]) -> dict[str, str]:
    """Each non-abstract row's position path, which is what the annex numbers.

    An abstract row is a heading with no cells. The annex writes those as unnumbered prose,
    so its numbering runs straight from the heading's parent to the heading's children -
    which is what collapsing them here reproduces.
    """

    def concrete_parent(code: str) -> str | None:
        parent = node[code].parent
        while parent is not None and node[parent].abstract:
            parent = node[parent].parent
        return parent

    siblings: dict[str | None, list[str]] = {}
    for code, header in node.items():
        if not header.abstract:
            siblings.setdefault(concrete_parent(code), []).append(code)
    for kids in siblings.values():
        kids.sort(key=lambda c: node[c].order)

    def path(code: str) -> str:
        parts, at = [], code
        while at is not None:
            parts.append(str(siblings[concrete_parent(at)].index(at) + 1))
            at = concrete_parent(at)
        return ".".join(reversed(parts))

    return {code: path(code) for code, header in node.items() if not header.abstract}


def article(label: str) -> str | None:
    m = ARTICLE.search(label)
    return m.group(1) if m else None


def joined(template: str, dpm: Mapping[str, Header], annex: Mapping[str, str]) -> list[Row]:
    paths = decimal_paths(dpm)
    out, missing, conflicts = [], [], []
    for code, ref in sorted(paths.items(), key=lambda kv: dpm[kv[0]].order):
        en = dpm[code].label
        sv = annex.get(ref)
        if sv is None:
            missing.append(f"{code} (expected annex {ref})")
            continue
        if (a_en := article(en)) and (a_sv := article(sv)) and a_en != a_sv:
            conflicts.append(f"{code}: {en!r} cites art.{a_en}, {sv!r} cites art.{a_sv}")
            continue
        out.append(Row(template, code, en, sv, ref, BROADER.get((template, code), "")))
    extra = sorted(set(annex) - set(paths.values()))
    if conflicts:
        raise SystemExit("the article a label cites disagrees between the two documents:\n  " + "\n  ".join(conflicts))
    if missing or extra:
        raise SystemExit(
            f"{template} and the annex are not the same shape.\n"
            f"  no annex row for: {missing}\n  annex rows unused: {extra}"
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--pdf", type=Path, help="a local copy, instead of fetching it")
    args = parser.parse_args()

    pdf = args.pdf
    if pdf is None:
        pdf = args.out.parent / "gl-2018-05-sv.pdf"
        if not pdf.exists():
            print(f"fetching {PDF_SV}")
            pdf.write_bytes(httpx.get(PDF_SV, follow_redirects=True, timeout=120).raise_for_status().content)
    lines = pdf_text(pdf)

    rows: list[Row] = []
    with duckdb.connect(str(DPM_DB), read_only=True) as con:
        for letter, template in TEMPLATES.items():
            rows.extend(joined(template, dpm_rows(con, template), annex_rows(lines, letter)))

    with args.out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["template", "row", "en", "sv", "annex_ref", "source", "note"])
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "template": r.template,
                    "row": r.row,
                    "en": r.en,
                    "sv": r.sv,
                    "annex_ref": r.annex_ref,
                    "source": SOURCE,
                    "note": r.note,
                }
            )
    checked = sum(1 for r in rows if article(r.en))
    print(f"wrote {args.out.relative_to(HERE.parent)}: {len(rows)} rows, {checked} verified by the article they cite")
    return 0


if __name__ == "__main__":
    sys.exit(main())
