"""Every column of one OpenMetadata table, rendered the way its description needs it.

The walk starts at the catalogue, not at the model: `read_table_metadata` says which
columns the table actually has, and each one is then resolved against the DPM. That order
is the point. A column the warehouse carries and the model does not is the anomaly worth
hearing about, and starting from the model would never show it.

A warehouse column is a (row, column) pair - `Y0101_r0130_c0020` - and carries no sheet. A
`.01` PAY template has six, so one column is six datapoints. Two consequences run through
this module. The row chain is the same for all six, because a sheet changes the metric and
the geography and not the hierarchy, so the tables are built once per pair. The validation
rules are **not** the same for all six, so they are gathered across every sheet and each one
says which variants it reaches. Presenting one sheet's rules as the column's would be wrong
for 186 of the 845 PAY rule-column pairs.

Nothing here writes. It renders, and reports what it could not render, so that a run can be
read before anything reaches OpenMetadata.

    uv run table_report.py SQLSASTest.FIDW_BI.dbo.Y_01_01
    uv run table_report.py SQLSASTest.FIDW_BI.dbo.Y_01_01 --column Y0101_r0130_c0020
    uv run table_report.py SQLSASTest.FIDW_BI.dbo.Y_01_01 --json

OM_HOST and OM_JWT_TOKEN come from the environment or a .env, as everywhere else here.
"""

import argparse
import json
import logging
import re
from collections.abc import Sequence
from typing import Any

import describe_table
import dpm_lookup
import row_chain

# The module's own logger, as ba_form_cell does it. Handlers are the caller's business:
# `main` sets them up for the command line, and a tool call inherits whatever its host has.
LOG = logging.getLogger(__name__)

# What a level says in the Swedish table when the guidelines' annex does not number it -
# every abstract heading row, and every template but A so far. The English stands in its
# place rather than a blank, because a missing row would break the hierarchy the table is
# there to show, and rather than a translation, because inventing one is the thing this
# whole path exists to avoid.
UNTRANSLATED = " *(not published in Swedish)*"


def swedish_steps(
    steps: Sequence[row_chain.Step], sv: dict[str, str], notes: dict[str, str] | None = None
) -> tuple[row_chain.Step, ...]:
    """The same chain with the published Swedish in place of each label.

    A level the annex does not number keeps its English, marked. A level whose Swedish does
    not line up with the English carries the note saying how, because a broader label that
    reads as a plain translation is the one thing this path exists to avoid. Pure.
    """
    carried = []
    for step in steps:
        swedish = sv.get(step.code, "").strip()
        # The marker goes after the label, which would leave a heading's trailing colon
        # stranded in the middle of the cell where `table()` can no longer see it.
        label = swedish or row_chain.TRAILING_COLON.sub("", step.label) + UNTRANSLATED
        note = (notes or {}).get(step.code, "").strip()
        if swedish and note:
            # The same stranding as below: the note goes after the label, so a Swedish
            # heading's colon has to come off before it, not after.
            label = row_chain.TRAILING_COLON.sub("", label) + f" *({note})*"
        carried.append(row_chain.Step(code=step.code, label=label, abstract=step.abstract))
    return tuple(carried)


def fold_rules(per_sheet: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One entry per rule, carrying the sheets it reaches.

    Keyed on code, severity, expression and activity rather than code alone: the same code
    is two different checks between module versions, and folding those together would say a
    rule is one thing when the model says it is two.
    """
    folded: dict[tuple[str, str, str, bool], dict[str, Any]] = {}
    for sheet, rules in per_sheet.items():
        for rule in rules:
            key = (rule["rule_code"], rule["severity"], rule.get("expression") or "", bool(rule.get("active", True)))
            entry = folded.setdefault(key, {**rule, "sheets": []})
            entry["sheets"].append(sheet)
    return [entry | {"sheets": sorted(entry["sheets"])} for entry in folded.values()]


def template_code(table_name: str) -> str:
    """`Y_01_01` as the model spells it, `Y_01.01`. The last underscore becomes a dot.

    Taken from the table's own name rather than from each column's prefix, because the
    table is one template by construction and a column that disagrees is a thing to report
    rather than a second opinion to follow.
    """
    return re.sub(r"^([A-Za-z]+_[0-9]{2})_([0-9]{2}.*)$", r"\1.\2", table_name)


def report(table_fqn: str, dpm_release: str | None = None, only: str | None = None) -> dict[str, Any]:
    """Every column of the OpenMetadata table, with its two tables, its checks and failures.

    One entry per datapoint column, in the order the catalogue gives them. `markdown_en`
    and `markdown_sv` are the row chain as a table; `checks` and `checks_markdown` are the
    validation rules across every variant, each naming the sheets it reaches. `described`
    carries what the column says now, so a caller knows what it would be replacing before
    it replaces anything.

    `errors` is the point of the whole thing, and so is what is not in it. A column that
    looks like a datapoint and is not one - a prefix from another template, no cell in the
    model, a chain that will not build - is recorded against its column and the walk goes
    on. A column that does not look like a datapoint at all is the warehouse's own
    bookkeeping and goes to `context_columns`: expected, not broken. An empty `errors` is
    the claim that every datapoint column below was built from the model.

    `only` resolves one column and leaves the rest alone. A template's columns are resolved
    one at a time against the store, so asking for one and walking all of them costs the
    whole table to answer a question about a sixtieth of it.

    Nothing here writes. It renders, so that a run can be read before anything reaches
    OpenMetadata.
    """
    catalogue = describe_table.read_table_metadata(table_fqn)
    if catalogue.get("error"):
        return {
            "table": table_fqn,
            "columns": [],
            "context_columns": [],
            "errors": [{"column": "", "error": catalogue["error"]}],
            "message": "",
        }

    name = table_fqn.rsplit(".", 1)[-1]
    code = template_code(name)
    layout = dpm_lookup.lookup_dpm_table(code)
    if not layout.get("found"):
        return {
            "table": table_fqn,
            "columns": [],
            "context_columns": [],
            "errors": [{"column": "", "error": f"{code}: {layout['message']}"}],
            "message": "",
        }

    sv = dpm_lookup.swedish_rows(layout["table"])
    notes = dpm_lookup.swedish_notes(layout["table"])
    sheets = [sheet["code"] for sheet in layout["sheets"]] or [None]
    labels = {header["code"]: header["label"] for header in layout["columns"]}
    expected_prefix = name.replace("_", "")
    LOG.info(
        "resolving columns against the model",
        extra={
            "table": table_fqn,
            "dpm_table": layout["table"],
            "catalogue_columns": len(catalogue.get("columns") or []),
            "sheets": len(sheets),
        },
    )

    columns: list[dict[str, Any]] = []
    context_columns: list[str] = []
    errors: list[dict[str, str]] = []

    # One connection and one memo for the whole walk. The table's version and its headers
    # are the same for every cell and cost about a third of each lookup; without this a
    # template of sixty-six columns asks for them four hundred times.
    memo: dict[tuple[str, str | None], tuple[dict[str, Any], list[dict[str, Any]]]] = {}

    wanted = [c for c in catalogue.get("columns") or [] if only is None or c["name"] == only]
    if only is not None and not wanted:
        LOG.warning("no such column in the catalogue", extra={"column": only, "table": table_fqn})
        errors.append({"column": only, "error": "no column of that name in the catalogue"})

    with dpm_lookup.open_store() as store:
        for column in wanted:
            column_name = column["name"]
            parts = describe_table.split_column_name(column_name)
            if parts is None:
                # Not a failure. A physical table carries the warehouse's own bookkeeping
                # beside the datapoints - Period_SK, Company_BK, Receive_Date, the open axis -
                # and none of it has a cell in the model, by construction. Y_01_02 has three
                # datapoint columns among twenty-three; calling the other twenty errors says
                # the table is broken when what it is, is a table.
                LOG.debug("context column", extra={"column": column_name})
                context_columns.append(column_name)
                continue
            if parts["prefix"].upper() != expected_prefix.upper():
                LOG.warning(
                    "column belongs to another template",
                    extra={"column": column_name, "prefix": parts["prefix"], "expected": expected_prefix},
                )
                errors.append(
                    {"column": column_name, "error": f"prefix {parts['prefix']} is not this table's {expected_prefix}"}
                )
                continue

            per_sheet: dict[str, list[dict[str, Any]]] = {}
            steps: tuple[row_chain.Step, ...] = ()
            for sheet in sheets:
                answer = dpm_lookup.lookup_dpm_cell(
                    layout["table"],
                    parts["row"],
                    parts["col"],
                    sheet=sheet,
                    dpm_release=dpm_release,
                    con=store,
                    memo=memo,
                )
                if not answer.get("found"):
                    continue
                per_sheet[sheet or ""] = answer.get("validation_rules") or []
                if not steps:
                    steps = tuple(
                        row_chain.Step(code=s["code"], label=s["label"], abstract=s["abstract"])
                        for s in answer["row_chain"]
                    )
            if not steps:
                LOG.warning(
                    "no cell in the model",
                    extra={"column": column_name, "row": parts["row"], "column_code": parts["col"]},
                )
                errors.append(
                    {
                        "column": column_name,
                        "error": f"no cell in {layout['table']} for r{parts['row']} c{parts['col']}",
                    }
                )
                continue

            checks = fold_rules(per_sheet)
            LOG.info("built", extra={"column": column_name, "levels": len(steps), "checks": len(checks)})
            label = labels.get(parts["col"])
            columns.append(
                {
                    "column": column_name,
                    "row": parts["row"],
                    "column_code": parts["col"],
                    "described": column.get("description", ""),
                    "markdown_en": row_chain.table(steps, label),
                    "markdown_sv": row_chain.table(swedish_steps(steps, sv, notes), label, heading=("Kod", "Rad")),
                    "checks": checks,
                    "checks_markdown": dpm_lookup.rules_markdown(checks),
                }
            )

    LOG.info(
        "done",
        extra={
            "built": len(columns),
            "context_columns": len(context_columns),
            "failed": len(errors),
        },
    )
    return {
        "table": table_fqn,
        "dpm_table": layout["table"],
        "columns": columns,
        "context_columns": context_columns,
        "errors": errors,
        "message": (
            f"{len(columns)} columns built, {len(context_columns)} context columns skipped, {len(errors)} failed. "
            "markdown_en and markdown_sv are the same row chain in the two languages; a Swedish level the "
            "guidelines' annex does not number keeps its English, marked. checks are gathered across every "
            "variant and each says which sheets it reaches, because a rule need not reach all of them. "
            "Nothing here has been written to OpenMetadata."
        ),
    }


REPORT_TABLE_COLUMNS_TOOL_NAME = "report_table_columns"
REPORT_TABLE_COLUMNS_TOOL_DEFINITION = {
    "type": "function",
    "function": {
        "name": REPORT_TABLE_COLUMNS_TOOL_NAME,
        "description": (
            "Resolve every column of an OpenMetadata table against the DPM in one call, instead of "
            "one lookup per column. Without a column name the answer is the summary: what would not "
            "resolve, which columns are context rather than datapoints, and one entry per column "
            "saying whether it already has a description. With one, that column's row chain as two "
            "markdown tables - English and the guidelines' published Swedish - the validation rules "
            "that reach it, and what it says today. Read the summary first: a column the warehouse "
            "carries and the model cannot explain is not one to describe from a guess. Reads only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "table_fqn": {
                    "type": "string",
                    "description": "Fully qualified table name, e.g. SQLSASTest.FIDW_BI.dbo.Y_01_01",
                },
                "column": {
                    "type": ["string", "null"],
                    "description": (
                        "One column of that table, e.g. Y0101_r0130_c0020. Null for the summary. The "
                        "whole table's markdown at once is hundreds of lines, so it is asked for a "
                        "column at a time."
                    ),
                },
            },
            "required": ["table_fqn", "column"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}


def report_table_columns(table_fqn: str, column: str | None = None) -> dict[str, Any]:
    """The tool behind the definition above: the summary, or one column in full.

    The markdown is left out of the summary on purpose. A PAY `.01` table has 66 columns and
    two tables each, which is hundreds of lines for an answer whose question was "which of
    these need doing". The column entries carry everything else, so the summary is enough to
    decide on and `column` is how you get the rest.
    """
    answer = report(table_fqn, only=column)
    if column:
        found = next((entry for entry in answer["columns"] if entry["column"] == column), None)
        if found is None:
            return {
                "table": table_fqn,
                "column": column,
                "found": False,
                "message": f"{column} is not among the columns built. Ask without a column for the list.",
            }
        return {"table": table_fqn, "found": True, **found}
    return {
        **answer,
        "columns": [
            {"column": entry["column"], "described": bool(entry.get("described"))} for entry in answer["columns"]
        ],
        "message": answer["message"] + " Ask again with a column name for its tables and checks.",
    }


def description_of(entry: dict[str, Any]) -> str:
    """One column's description, as the report would have it written. Pure.

    The two tables and then the checks, each under a heading, because a reader opening a
    column wants the hierarchy first and the rules second. Nothing is added that the entry
    does not carry: a column with no checks gets no empty Checks heading.
    """
    # No headings over the two tables: each says which language it is in its own header,
    # and a line reading "Row" above a column already headed Row says nothing twice.
    parts = [entry["markdown_en"], entry["markdown_sv"]]
    if entry.get("checks_markdown"):
        parts += ["### Checks", entry["checks_markdown"]]
    return "\n\n".join(parts)


def write(answer: dict[str, Any], commit: bool = False) -> dict[str, Any]:
    """Write every built column's description, or say what would be written.

    `expect_current` is taken from what the walk already read, so the guard that refuses a
    column which already says something is satisfied by the thing that read it - no second
    round trip, and no column replaced without its current text having been seen.

    A dry run is the default. This replaces what a person may have written, and a flag is a
    cheaper way to find that out than a restore.

    The server answers 200 for a write a bot token was not allowed to make, keeping the old
    text. write_column_metadata reads back and compares, so a refusal arrives as one here
    rather than as silence. If every column comes back refused, the token is the reason:
    OpenMetadata denies a bot token the replacement of a non-empty description.
    """
    results: list[dict[str, Any]] = []
    for entry in answer["columns"]:
        text = description_of(entry)
        if not commit:
            LOG.info("would write", extra={"column": entry["column"], "bytes": len(text)})
            results.append({"column": entry["column"], "written": False, "reason": "dry run"})
            continue
        outcome = describe_table.write_column_metadata(
            answer["table"], entry["column"], description=text, expect_current=entry.get("described") or None
        )
        if outcome.get("written"):
            LOG.info("written", extra={"column": entry["column"]})
        else:
            LOG.warning("refused", extra={"column": entry["column"], "reason": outcome.get("reason")})
        results.append({"column": entry["column"], **outcome})
    written = sum(1 for r in results if r.get("written"))
    LOG.info("writes done", extra={"written": written, "refused": len(results) - written, "committed": commit})
    return {"table": answer["table"], "written": written, "refused": len(results) - written, "results": results}


def render(answer: dict[str, Any], column: str | None = None) -> str:
    """The report as a person reads it. Pure, so the shape is testable without a server.

    Without `column`, the summary: what failed first, because that is what a reader is
    deciding on, then one line per column saying whether it already says something. With
    one, that column's two tables and its checks in full.
    """
    if column:
        found = next((entry for entry in answer["columns"] if entry["column"] == column), None)
        if found is None:
            known = ", ".join(entry["column"] for entry in answer["columns"]) or "none"
            return f"{column} is not among the columns built. Built: {known}"
        return "\n\n".join(
            part
            for part in (
                f"## {found['column']}",
                found["markdown_en"],
                found["markdown_sv"],
                ("### Checks\n\n" + found["checks_markdown"]) if found["checks_markdown"] else "",
                ("### Says now\n\n" + found["described"]) if found.get("described") else "",
            )
            if part
        )

    lines = [answer["message"], ""]
    if answer["errors"]:
        lines.append("Errors")
        lines += [f"  x {error['column'] or answer['table']}: {error['error']}" for error in answer["errors"]]
        lines.append("")
    if answer.get("context_columns"):
        lines += ["Context columns, not datapoints", "  " + ", ".join(answer["context_columns"]), ""]
    if answer["columns"]:
        lines.append("Columns")
        lines += [
            f"  {entry['column']}  {'described already' if entry.get('described') else 'empty'}"
            for entry in answer["columns"]
        ]
    return "\n".join(lines)


def main() -> None:
    import logger

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("fqn", help="table FQN, e.g. SQLSASTest.FIDW_BI.dbo.Y_01_01")
    parser.add_argument("--column", help="print this one column's two tables and its checks, in full")
    parser.add_argument("--release", help="a DPM release code, if not the default one")
    parser.add_argument("--json", action="store_true", help="the whole answer as JSON, for anything downstream")
    parser.add_argument("--log-level", default="INFO", help="DEBUG for a line per column, WARNING for failures only")
    parser.add_argument(
        "--write", action="store_true", help="write each built column's description back to OpenMetadata"
    )
    parser.add_argument("--commit", action="store_true", help="with --write: write for real, not a dry run")
    args = parser.parse_args()

    # Here rather than at import: handlers belong to whoever owns the process, and this
    # module is also a tool call inside someone else's.
    logger.setup_console_logging(args.log_level)

    answer = report(args.fqn, dpm_release=args.release, only=args.column)

    if args.write:
        if answer["errors"] and args.commit:
            raise SystemExit(
                f"  {len(answer['errors'])} column(s) would not resolve. Read them first: "
                "a table half described from the model and half not is worse than one not described."
            )
        outcome = write(answer, commit=args.commit)
        print(json.dumps(outcome, ensure_ascii=False, indent=2, default=str) if args.json else render(answer))
        # A dry run refuses nothing; it only declines to write. Exiting non-zero on one
        # would make the safe mode look like the failing one.
        if args.commit and outcome["refused"]:
            raise SystemExit(1)
        return

    if args.json:
        print(json.dumps(answer, ensure_ascii=False, indent=2, default=str))
    else:
        print(render(answer, args.column))

    # A column the warehouse carries and the model cannot explain is the thing this exists
    # to surface, so it is worth an exit code: a run of this in a pipeline should fail on
    # one rather than print it and look like success.
    if answer["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
