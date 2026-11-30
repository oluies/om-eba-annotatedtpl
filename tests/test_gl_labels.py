"""Swedish row labels for PAY, and the key that makes the join checkable.

The annex numbers its rows `1.3.1.2.6` and the DPM codes them `r0190`; nothing connects
the two but the shape of the tree. A structural join is exactly the kind that can be
plausibly wrong, so the tests lean on the one part of it that is not positional: eleven of
the 33 rows name an RTS article in the label itself, in both languages.

That check needs only the committed CSV, so unlike the DPM-backed tests it runs on a
runner as well as here.
"""

import csv
import re

from conftest import REPO, needs_dpm2

LABELS = REPO / "source" / "gl_labels.csv"
ARTICLE = re.compile(r"art\.?\s*(\d+)", re.IGNORECASE)
NOTED = {("Y_01.01", "0010")}


def labels() -> list[dict[str, str]]:
    with LABELS.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_the_article_a_label_cites_agrees_between_the_two_documents():
    """The independent key. Position could be wrong and still look right; an article number
    is in the text, so it cannot be wrong by being off by one row."""
    checked, disagreed = 0, []
    for row in labels():
        en, sv = ARTICLE.search(row["en"]), ARTICLE.search(row["sv"])
        if not (en and sv):
            continue
        checked += 1
        if en.group(1) != sv.group(1):
            disagreed.append(f"{row['template']} r{row['row']}: art.{en.group(1)} vs art.{sv.group(1)}")
    assert checked >= 11, f"only {checked} rows carry an article on both sides; the guard has gone quiet"
    assert not disagreed, disagreed


def test_every_row_is_a_row_of_its_template():
    """Read from 05-datapoints.csv, so a label attached to a row that does not exist fails
    without the DPM download."""
    with (REPO / "05-datapoints.csv").open(encoding="utf-8", newline="") as handle:
        real = {(r["template"], r["row_code"]) for r in csv.DictReader(handle)}
    unknown = sorted({(r["template"], r["row"]) for r in labels()} - real)
    assert not unknown, f"{unknown} are not rows of their template"


def test_a_row_and_an_annex_reference_are_each_used_once():
    rows = labels()
    assert len({(r["template"], r["row"]) for r in rows}) == len(rows), "a row is labelled twice"
    assert len({(r["template"], r["annex_ref"]) for r in rows}) == len(rows), "an annex row is used twice"


def test_nothing_is_shipped_empty():
    for row in labels():
        assert row["sv"].strip(), f"{row['row']} has no Swedish"
        assert row["source"] == "EBA/GL/2018/05"


def test_the_rows_whose_wording_is_broader_are_the_ones_we_know_about():
    """Template A is titled for payment transactions generally and Y_01.01 is the
    credit-transfer instance, so its top row says `Betalningstransaktioner` where the DPM
    says `Credit transfers`. Both are each document's own wording. Recorded rather than
    silently shipped as a translation, and pinned here so a new one cannot slip in unseen."""
    noted = {(r["template"], r["row"]) for r in labels() if r["note"].strip()}
    assert noted == NOTED


@needs_dpm2
def test_the_annex_reference_is_still_the_rows_position_in_the_dpm():
    """The join itself, against the model. Collapse the abstract heading rows - the annex
    does not number them - and the decimal path is the sequence of sibling positions."""
    import sys

    sys.path.insert(0, str(REPO / "source"))
    import duckdb
    from fetch_gl_labels import DPM_DB, decimal_paths, dpm_rows

    with duckdb.connect(str(DPM_DB), read_only=True) as con:
        paths = decimal_paths(dpm_rows(con, "Y_01.01"))
    wrong = [
        f"r{r['row']}: csv says {r['annex_ref']}, the model says {paths.get(r['row'])}"
        for r in labels()
        if r["template"] == "Y_01.01" and paths.get(r["row"]) != r["annex_ref"]
    ]
    assert not wrong, wrong
    assert len(paths) == len([r for r in labels() if r["template"] == "Y_01.01"]), (
        "every concrete row of Y_01.01 should have a label"
    )
