"""Walking a catalogue table against the model, and saying what would not resolve."""

from typing import Any

import httpx
import pytest

import describe_table
import table_report
from conftest import needs_dpm2
from row_chain import Step

TABLE = "SQLSASTest.FIDW_BI.dbo.Y_01_01"


def test_the_template_code_comes_from_the_table_name():
    assert table_report.template_code("Y_01_01") == "Y_01.01"
    assert table_report.template_code("F_04_04_1") == "F_04.04_1"


def test_an_untranslated_level_keeps_its_english_and_is_marked():
    """A blank would break the hierarchy the table is there to show, and a translation is
    the thing this whole path exists to avoid."""
    steps = (Step("0010", "Credit transfers", False), Step("0160", "Of which broken down", True))
    done = table_report.swedish_steps(steps, {"0010": "Betalningstransaktioner"})
    assert done[0].label == "Betalningstransaktioner"
    assert done[1].label == "Of which broken down *(not published in Swedish)*"
    assert done[1].abstract is True


def test_the_marker_does_not_strand_a_heading_colon():
    """The marker goes after the label, so the colon has to come off before it is appended
    or it ends up mid-cell where the table renderer can no longer see it."""
    steps = (Step("0120", "Of which fraudulent credit transfers by fraud types:", True),)
    assert table_report.swedish_steps(steps, {})[0].label == (
        "Of which fraudulent credit transfers by fraud types *(not published in Swedish)*"
    )


def test_one_code_in_two_module_versions_stays_two_checks():
    """Folding them together would say a rule is one thing where the model says it is two."""
    folded = table_report.fold_rules(
        {
            "0010": [{"rule_code": "v1_s", "severity": "warning", "expression": "a", "active": True}],
            "0020": [{"rule_code": "v1_s", "severity": "error", "expression": "a", "active": True}],
        }
    )
    assert len(folded) == 2
    assert sorted(entry["severity"] for entry in folded) == ["error", "warning"]


def test_a_rule_on_both_sheets_names_both():
    folded = table_report.fold_rules(
        {
            "0020": [{"rule_code": "v1_s", "severity": "warning", "expression": "a", "active": True}],
            "0010": [{"rule_code": "v1_s", "severity": "warning", "expression": "a", "active": True}],
        }
    )
    assert len(folded) == 1
    assert folded[0]["sheets"] == ["0010", "0020"]


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """read_table_metadata builds Settings() itself, so the env has to satisfy it before
    the patched client is ever reached."""
    monkeypatch.setenv("OM_HOST", "http://om.test/api")
    monkeypatch.setenv("OM_JWT_TOKEN", "test")


def fake_catalogue(columns):
    def fake(request):
        return httpx.Response(200, json={"name": "Y_01_01", "columns": columns})

    return lambda settings: httpx.Client(base_url="http://om.test/api", transport=httpx.MockTransport(fake))


@needs_dpm2
def test_the_walk_reports_what_it_could_not_resolve(monkeypatch):
    """The walk starts at the catalogue, so a column the warehouse carries and the model
    does not is the anomaly worth hearing about."""
    monkeypatch.setattr(
        describe_table,
        "client",
        fake_catalogue(
            [
                {"name": "Y0101_r0130_c0020", "dataType": "DOUBLE"},
                {"name": "Open_Axis_1", "dataType": "VARCHAR"},
                {"name": "Submitted_At", "dataType": "TIMESTAMP"},
                {"name": "Y0202_r0010_c0010", "dataType": "DOUBLE"},
                {"name": "Y0101_r9999_c0020", "dataType": "DOUBLE"},
            ]
        ),
    )
    answer = table_report.report(TABLE)

    assert answer["dpm_table"] == "Y_01.01"
    assert [c["column"] for c in answer["columns"]] == ["Y0101_r0130_c0020"]
    # The warehouse's own bookkeeping is expected, not broken.
    assert answer["context_columns"] == ["Open_Axis_1", "Submitted_At"]
    said = {error["column"]: error["error"] for error in answer["errors"]}
    assert "Submitted_At" not in said
    assert "is not this table's Y0101" in said["Y0202_r0010_c0010"]
    assert "no cell in Y_01.01 for r9999" in said["Y0101_r9999_c0020"]


@needs_dpm2
def test_the_two_tables_carry_the_two_languages(monkeypatch):
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    built = table_report.report(TABLE)["columns"][0]

    assert "| 0130 |" in built["markdown_en"]
    assert "Issuance of a payment order by the fraudster" in built["markdown_en"]
    assert "*Betalningstransaktioner*" not in built["markdown_en"]

    assert "Betalningstransaktioner" in built["markdown_sv"]
    # 0120 is an abstract heading row, which the annex does not number.
    assert "*(not published in Swedish)*" in built["markdown_sv"]


@needs_dpm2
def test_a_catalogue_that_will_not_answer_is_one_error_and_no_columns(monkeypatch):
    def refuse(settings):
        def fake(request):
            return httpx.Response(401, json={"code": 401, "message": "no"})

        return httpx.Client(base_url="http://om.test/api", transport=httpx.MockTransport(fake))

    monkeypatch.setattr(describe_table, "client", refuse)
    answer = table_report.report(TABLE)
    assert answer["columns"] == []
    assert len(answer["errors"]) == 1


# --- the CLI's own output -----------------------------------------------------------------

SUMMARY: dict[str, Any] = {
    "table": "SQLSASTest.FIDW_BI.dbo.Y_01_01",
    "message": "1 columns built, 1 context columns skipped, 1 failed.",
    "columns": [
        {
            "column": "Y0101_r0130_c0020",
            "described": "",
            "markdown_en": "| Code | Row |",
            "markdown_sv": "| Kod | Rad |",
            "checks_markdown": "- **v1_s** - warning",
        }
    ],
    "context_columns": ["Open_Axis_1"],
    "errors": [{"column": "Submitted_At", "error": "neither a datapoint column nor the open axis"}],
}


def test_the_summary_puts_the_failures_first():
    """That is what a reader is deciding on."""
    lines = table_report.render(SUMMARY).splitlines()
    assert lines[0].startswith("1 columns built")
    assert "Errors" in lines
    assert lines[lines.index("Errors") + 1] == "  x Submitted_At: neither a datapoint column nor the open axis"
    assert lines.index("Errors") < lines.index("Columns")


def test_the_summary_says_which_columns_already_say_something():
    assert "Y0101_r0130_c0020  empty" in table_report.render(SUMMARY)
    entry = {**SUMMARY["columns"][0], "described": "text"}
    said = {**SUMMARY, "columns": [entry]}
    assert "Y0101_r0130_c0020  described already" in table_report.render(said)


def test_one_column_prints_both_tables_and_its_checks():
    out = table_report.render(SUMMARY, column="Y0101_r0130_c0020")
    assert "| Code | Row |" in out
    assert "| Kod | Rad |" in out
    assert "- **v1_s** - warning" in out


def test_an_unknown_column_says_which_ones_there_are():
    out = table_report.render(SUMMARY, column="Y0101_r9999_c0020")
    assert "is not among the columns built" in out
    assert "Y0101_r0130_c0020" in out


# --- the tool behind the definition -------------------------------------------------------


@needs_dpm2
def test_the_summary_leaves_the_markdown_out(monkeypatch):
    """A PAY .01 table has 66 columns and two tables each. That is hundreds of lines for an
    answer whose question was which of these need doing."""
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    answer = table_report.report_table_columns(TABLE)
    assert answer["columns"] == [{"column": "Y0101_r0130_c0020", "described": False}]
    assert "markdown_en" not in answer["columns"][0]
    assert "Ask again with a column name" in answer["message"]


@needs_dpm2
def test_one_column_comes_back_whole(monkeypatch):
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    answer = table_report.report_table_columns(TABLE, "Y0101_r0130_c0020")
    assert answer["found"] is True
    assert answer["markdown_en"] and answer["markdown_sv"]
    assert "checks" in answer


@needs_dpm2
def test_an_unknown_column_is_said_so_rather_than_raised(monkeypatch):
    """A tool reports its failures; it does not raise them."""
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    answer = table_report.report_table_columns(TABLE, "Y0101_r9999_c0020")
    assert answer["found"] is False
    assert "Ask without a column" in answer["message"]


def test_a_row_whose_swedish_is_broader_carries_the_note():
    """fetch_gl_labels records such a row rather than shipping it as a translation. A
    broader label that reads as a plain translation is what this path exists to avoid."""
    steps = (Step("0010", "Credit transfers", False),)
    done = table_report.swedish_steps(
        steps, {"0010": "Betalningstransaktioner"}, {"0010": "annex 2 names this row more broadly"}
    )
    assert done[0].label == "Betalningstransaktioner *(annex 2 names this row more broadly)*"


def test_a_note_without_a_swedish_label_is_not_shown_twice():
    """The English fallback already says the level is untranslated; a note about a Swedish
    label that is not there would say nothing."""
    steps = (Step("0010", "Credit transfers", False),)
    done = table_report.swedish_steps(steps, {}, {"0010": "a note"})
    assert done[0].label == "Credit transfers *(not published in Swedish)*"


@needs_dpm2
def test_the_real_note_reaches_the_rendered_table(monkeypatch):
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    built = table_report.report(TABLE)["columns"][0]
    assert "the DPM names the instrument" in built["markdown_sv"]
    assert "the DPM names the instrument" not in built["markdown_en"]


@needs_dpm2
def test_asking_for_one_column_resolves_only_that_one(monkeypatch):
    """A template's columns are resolved one at a time against the store, so walking all of
    them to answer about a sixtieth is the whole table's cost for nothing."""
    monkeypatch.setattr(
        describe_table,
        "client",
        fake_catalogue([{"name": "Y0101_r0130_c0020"}, {"name": "Y0101_r0190_c0020"}]),
    )
    answer = table_report.report(TABLE, only="Y0101_r0130_c0020")
    assert [c["column"] for c in answer["columns"]] == ["Y0101_r0130_c0020"]


@needs_dpm2
def test_asking_for_a_column_the_catalogue_lacks_is_an_error(monkeypatch):
    monkeypatch.setattr(describe_table, "client", fake_catalogue([{"name": "Y0101_r0130_c0020"}]))
    answer = table_report.report(TABLE, only="Nope")
    assert answer["columns"] == []
    assert answer["errors"][0]["column"] == "Nope"


def test_a_swedish_label_with_a_note_loses_its_colon_too():
    """The note goes after the label, so a Swedish heading's colon strands without this."""
    steps = (Step("0010", "Credit transfers", False),)
    done = table_report.swedish_steps(steps, {"0010": "Betalningstransaktioner:"}, {"0010": "broader"})
    assert done[0].label == "Betalningstransaktioner *(broader)*"


# --- writing back ---------------------------------------------------------------------


ENTRY = {
    "column": "Y0101_r0130_c0020",
    "described": "what it says today",
    "markdown_en": "| Code | Row |",
    "markdown_sv": "| Kod | Rad |",
    "checks_markdown": "- **v1_s** - warning",
}


def test_the_description_carries_both_tables_then_the_checks():
    """No heading over either table: each says which language it is in its own header, and
    a line reading Row above a column already headed Row says nothing twice."""
    text = table_report.description_of(ENTRY)
    assert text.index("| Code | Row |") < text.index("| Kod | Rad |") < text.index("### Checks")
    assert "### Row" not in text and "### Rad" not in text


def test_a_column_with_no_checks_gets_no_empty_heading():
    text = table_report.description_of({**ENTRY, "checks_markdown": ""})
    assert "### Checks" not in text


def test_a_dry_run_writes_nothing():
    """The default, because this replaces what a person may have written and a flag is a
    cheaper way to find that out than a restore."""
    calls = []
    answer = {"table": TABLE, "columns": [ENTRY]}
    outcome = table_report.write(answer)
    assert calls == []
    assert outcome["written"] == 0
    assert outcome["results"][0]["reason"] == "dry run"


def test_committing_passes_what_the_walk_already_read_as_expect_current(monkeypatch):
    """The guard that refuses a column which already says something is satisfied by the
    thing that read it - no second round trip."""
    seen = {}

    def fake_write(table_fqn, column_name, description=None, display_name=None, expect_current=None, terms=None):
        seen.update({"fqn": table_fqn, "column": column_name, "expect": expect_current, "text": description})
        return {"written": True}

    monkeypatch.setattr(describe_table, "write_column_metadata", fake_write)
    outcome = table_report.write({"table": TABLE, "columns": [ENTRY]}, commit=True)
    assert seen["expect"] == "what it says today"
    assert seen["column"] == "Y0101_r0130_c0020"
    assert outcome["written"] == 1


def test_a_refusal_is_counted_and_reported(monkeypatch):
    """The server answers 200 for a write a bot token was not allowed to make, so a refusal
    has to arrive as one rather than as silence."""
    monkeypatch.setattr(
        describe_table,
        "write_column_metadata",
        lambda *a, **k: {"written": False, "reason": "a bot token cannot overwrite a non-empty description"},
    )
    outcome = table_report.write({"table": TABLE, "columns": [ENTRY]}, commit=True)
    assert outcome["written"] == 0
    assert outcome["refused"] == 1
    assert "bot token" in outcome["results"][0]["reason"]


def test_the_command_line_offers_the_write_flags():
    """A flag added to the body and not to the parser is an AttributeError on the first
    real run, and no test of `write` alone would see it."""
    import argparse
    import contextlib
    import io

    help_text = io.StringIO()
    with contextlib.redirect_stdout(help_text), contextlib.suppress(SystemExit):
        import sys

        argv = sys.argv
        sys.argv = ["table_report.py", "--help"]
        try:
            table_report.main()
        finally:
            sys.argv = argv
    said = help_text.getvalue()
    assert "--write" in said
    assert "--commit" in said
    assert isinstance(argparse.ArgumentParser(), argparse.ArgumentParser)


@needs_dpm2
def test_a_table_of_mostly_bookkeeping_is_not_a_table_of_mostly_errors(monkeypatch):
    """Y_01_02 carries three datapoint columns among twenty-three. Calling the other twenty
    failures said the table was broken when what it was, was a table - and the commit guard
    then refused to write any of it."""
    monkeypatch.setattr(
        describe_table,
        "client",
        fake_catalogue(
            [
                {"name": "Y0101_r0130_c0020"},
                {"name": "Data_Delivery_SK"},
                {"name": "Period_SK"},
                {"name": "Company_BK"},
                {"name": "Receive_Date"},
                {"name": "ReferenceDate"},
            ]
        ),
    )
    answer = table_report.report(TABLE)
    assert answer["errors"] == []
    assert len(answer["columns"]) == 1
    assert len(answer["context_columns"]) == 5
