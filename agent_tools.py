"""The tool definitions an agent registers, and the one dispatcher that runs them.

Seventeen tools, from five modules, assembled here so a host application imports one name
instead of seventeen and cannot end up with a definition registered but not dispatched:

    lookup_datapoint        resolve a column name to its datapoint, and to the display
                            name to use for it                      (pay42_lookup.py)
    read_table_metadata     what a table and its columns say now
    write_column_metadata   set one column's description, display name and terms
    write_table_metadata    the same for the table itself            (describe_table.py)
    lookup_dpm_table        a template from any framework in the DPM, with its axes
    lookup_dpm_cell         one cell of any template: dimensions, type, rules
    lookup_dpm_datapoint    a reported dp<N> id back to the cell it is
    lookup_dpm_property     a report's column header, e.g. qGDF, to the property it names
    lookup_dpm_rule         a validation code, e.g. v0174_m, to the check it stands for
    lookup_dpm_rules        the other way: every rule that reaches one template
    lookup_dpm_dimensions   what a template breaks down by, and under which wording
    lookup_dpm_cells        the cells one dimension member covers - an aggregate's codes
    lookup_dpm_sums         which rows add up to which, from the validation rules
    lookup_dpm_history      what has happened to a datapoint, or to a coordinate,
                            across every release: moved, relabelled, respecified
                                                                    (dpm_lookup.py)
    explain_report          what a reported file is: its template, its module versions
                            and what each column header means
    check_report            run a module's rules against a reported xBRL-CSV file, and
                            say which it could not evaluate       (check_instance.py)
    explain_bim_measure     one measure of an SSAS tabular model, with every DPM
                            coordinate in its DAX resolved to the cell it is
                                                                    (explain_bim.py)

A tool lives in three places - the `ToolName` member, the `case` arm in `_run` and the
definition in `TOOLS` - and dropping one means dropping all three. Removing only the
member is the dangerous half-edit: `match` evaluates its arms in order, so the first arm
naming a member that is gone raises AttributeError, and *every* tool dispatched after it
fails with `type object 'ToolName' has no attribute ...` - including tools that are
perfectly fine. The test suite pins the three against each other.

Registration, with the OpenAI-shaped tools parameter:

    from agent_tools import TOOLS, dispatch
    response = client.chat.completions.create(model=..., messages=..., tools=list(TOOLS))

Dispatch, from a tool call:

    result = dispatch(call.function.name, call.function.arguments)

`arguments` arrives as a JSON string, not a dict, which is the mistake this function
exists to absorb - it takes either. Every tool here is synchronous and blocks on a socket
or a file, so from an async loop:

    result = await asyncio.to_thread(dispatch, call.function.name, call.function.arguments)

Reading needs `PAY42_DB` to point at the built store; the catalogue tools need `OM_HOST`
and `OM_JWT_TOKEN`; the warehouse enrichment needs `BA_SERVER`. Each tool reports what it
is missing rather than failing the turn.

Trying one from a shell, before any of that:

    uv run agent_tools.py                       # the definitions the model will be shown
    uv run agent_tools.py lookup_dpm_sums table='F 12.01.a' module=FINREP9 version=null

The thirteen DPM-backed tools are the exception - the ten lookups, the two that read a
reported file, and the one that reads a tabular model: they need a 139 MB database that a
checkout does not have, so they are
registered only when it is there. A tool whose every answer is "not
downloaded" costs a turn and teaches the model to stop calling it. `dispatch` still knows
them either way, so a host that registered them before the file moved does not break.
"""

import datetime
import decimal
import enum
import json
import sys
from typing import Any

import check_instance
import describe_table
import dpm_lookup
import explain_bim
import pay42_lookup
import table_report


class ToolName(enum.StrEnum):
    """The names as the definitions spell them. One source, so they cannot drift."""

    LOOKUP_DATAPOINT = pay42_lookup.LOOKUP_DATAPOINT_TOOL_NAME
    READ_TABLE_METADATA = describe_table.READ_TABLE_METADATA_TOOL_NAME
    WRITE_COLUMN_METADATA = describe_table.WRITE_COLUMN_METADATA_TOOL_NAME
    WRITE_TABLE_METADATA = describe_table.WRITE_TABLE_METADATA_TOOL_NAME
    LOOKUP_DPM_TABLE = dpm_lookup.LOOKUP_DPM_TABLE_TOOL_NAME
    LOOKUP_DPM_CELL = dpm_lookup.LOOKUP_DPM_CELL_TOOL_NAME
    LOOKUP_DPM_DATAPOINT = dpm_lookup.LOOKUP_DPM_DATAPOINT_TOOL_NAME
    LOOKUP_DPM_PROPERTY = dpm_lookup.LOOKUP_DPM_PROPERTY_TOOL_NAME
    LOOKUP_DPM_RULE = dpm_lookup.LOOKUP_DPM_RULE_TOOL_NAME
    LOOKUP_DPM_RULES = dpm_lookup.LOOKUP_DPM_RULES_TOOL_NAME
    LOOKUP_DPM_DIMENSIONS = dpm_lookup.LOOKUP_DPM_DIMENSIONS_TOOL_NAME
    LOOKUP_DPM_CELLS = dpm_lookup.LOOKUP_DPM_CELLS_TOOL_NAME
    LOOKUP_DPM_SUMS = dpm_lookup.LOOKUP_DPM_SUMS_TOOL_NAME
    LOOKUP_DPM_HISTORY = dpm_lookup.LOOKUP_DPM_HISTORY_TOOL_NAME
    CHECK_REPORT = check_instance.CHECK_REPORT_TOOL_NAME
    EXPLAIN_REPORT = check_instance.EXPLAIN_REPORT_TOOL_NAME
    EXPLAIN_BIM_MEASURE = explain_bim.EXPLAIN_BIM_MEASURE_TOOL_NAME
    REPORT_TABLE_COLUMNS = table_report.REPORT_TABLE_COLUMNS_TOOL_NAME


TOOLS = (
    pay42_lookup.LOOKUP_DATAPOINT_TOOL_DEFINITION,
    *describe_table.CATALOGUE_TOOL_DEFINITIONS,
    *(dpm_lookup.DPM_TOOL_DEFINITIONS if dpm_lookup.available() else ()),
    # Same database, same guard: the checker reads the rules out of it.
    *(
        (check_instance.CHECK_REPORT_TOOL_DEFINITION, check_instance.EXPLAIN_REPORT_TOOL_DEFINITION)
        if dpm_lookup.available()
        else ()
    ),
    # Same database again: a coordinate is resolved against it. Only the single-measure
    # view is offered - the bulk reports are a release-time job for a person, and their
    # answer is hundreds of lines.
    *((explain_bim.EXPLAIN_BIM_MEASURE_TOOL_DEFINITION,) if dpm_lookup.available() else ()),
    # And again: every column of the table is resolved against the same store.
    *((table_report.REPORT_TABLE_COLUMNS_TOOL_DEFINITION,) if dpm_lookup.available() else ()),
)


def jsonable(value: Any) -> Any:
    """The same answer with nothing in it that plain json.dumps refuses.

    A host serialises a tool answer before handing it back to the model, and the obvious
    way to do that is `json.dumps(dispatch(...))` - no `default=`. DuckDB hands back the
    column's own type, so the DPM's module validity window arrives as two datetime.date
    objects and that call raises TypeError, losing the turn rather than the answer. Dates
    become ISO strings, which is how the model reads them anyway; a Decimal becomes a
    float, since every numeric in these answers is a count or an amount, not money being
    added up here.

    `case dict()` and `case list()` are class patterns, not captures, so recursion is on
    shape. datetime.datetime is a subclass of date and isoformat covers both.
    """
    match value:
        case dict():
            return {key: jsonable(item) for key, item in value.items()}
        case list() | tuple():
            return [jsonable(item) for item in value]
        case datetime.date() | datetime.time():
            return value.isoformat()
        case decimal.Decimal():
            return float(value)
        case _:
            return value


def dispatch(name: str, arguments: str | dict[str, Any]) -> dict[str, Any]:
    """Run one tool call and return its answer, ready to be serialised back.

    The `case ToolName.X` arms are dotted names, so they are value patterns rather than
    capture patterns - a bare `case X` would bind every name and match the first arm for
    every tool. The final arm answers rather than raising: an unknown tool name is
    something the model can correct if it is told, and nothing if the turn dies.

    `.get` for the optional arguments. A strict schema requires every property, so they
    arrive as nulls rather than absent, but a model that drops one should not raise a
    KeyError inside the loop.
    """
    try:
        args = json.loads(arguments) if isinstance(arguments, str) else arguments
        return jsonable(_run(name, args))
    except ValueError as exc:
        # JSONDecodeError is a ValueError, but not the only one json.loads raises: an
        # integer literal over 4300 digits trips CPython's conversion limit with a plain
        # ValueError, and that would have escaped a handler written for the subclass.
        return {"error": f"arguments were not usable JSON: {type(exc).__name__}: {exc}"}
    except Exception as exc:  # noqa: BLE001 - a tool failure is a turn the model can still use
        return {"error": f"{name} failed: {type(exc).__name__}: {exc}"}


def _run(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """The dispatch itself, so the error handling above reads as one thing."""
    match name:
        case ToolName.LOOKUP_DATAPOINT:
            return pay42_lookup.lookup_datapoint(args["column_name"], args.get("variant"))
        case ToolName.READ_TABLE_METADATA:
            return describe_table.read_table_metadata(args["table_fqn"])
        case ToolName.WRITE_COLUMN_METADATA:
            return describe_table.write_column_metadata(
                args["table_fqn"],
                args["column_name"],
                args.get("description"),
                args.get("display_name"),
                args.get("expect_current"),
                args.get("terms"),
            )
        case ToolName.WRITE_TABLE_METADATA:
            return describe_table.write_table_metadata(
                args["table_fqn"],
                args.get("description"),
                args.get("display_name"),
                args.get("expect_current"),
            )
        case ToolName.REPORT_TABLE_COLUMNS:
            return table_report.report_table_columns(args["table_fqn"], args.get("column"))
        case ToolName.EXPLAIN_BIM_MEASURE:
            return explain_bim.explain_bim_measure(
                args["bim"], args["measure"], args.get("release"), args.get("frameworks")
            )
        case ToolName.LOOKUP_DPM_TABLE:
            return dpm_lookup.lookup_dpm_table(args["table"])
        case ToolName.LOOKUP_DPM_CELL:
            return dpm_lookup.lookup_dpm_cell(
                args["table"], args["row"], args["column"], args.get("sheet"), args.get("dpm_release")
            )
        case ToolName.LOOKUP_DPM_DIMENSIONS:
            return dpm_lookup.lookup_dpm_dimensions(
                args["table"], args.get("module"), args.get("version"), args.get("dpm_release")
            )
        case ToolName.LOOKUP_DPM_CELLS:
            return dpm_lookup.lookup_dpm_cells(
                args["table"],
                args["dimension"],
                args["member"],
                args.get("module"),
                args.get("version"),
                args.get("dpm_release"),
            )
        case ToolName.LOOKUP_DPM_SUMS:
            return dpm_lookup.lookup_dpm_sums(
                args["table"], args["module"], args.get("version"), args.get("dpm_release")
            )
        case ToolName.LOOKUP_DPM_HISTORY:
            return dpm_lookup.lookup_dpm_history(
                args.get("datapoint"),
                args.get("table"),
                args.get("row"),
                args.get("column"),
                args.get("sheet"),
            )
        case ToolName.LOOKUP_DPM_DATAPOINT:
            return dpm_lookup.lookup_dpm_datapoint(args["datapoint"])
        case ToolName.LOOKUP_DPM_PROPERTY:
            return dpm_lookup.lookup_dpm_property(args["code"])
        case ToolName.LOOKUP_DPM_RULE:
            return dpm_lookup.lookup_dpm_rule(args["rule_code"])
        case ToolName.LOOKUP_DPM_RULES:
            return dpm_lookup.lookup_dpm_rules(
                args["table"], args["module"], args.get("version"), args.get("dpm_release")
            )
        case ToolName.EXPLAIN_REPORT:
            return check_instance.explain_report(args.get("instance"), args.get("limit") or 5, args.get("text"))
        case ToolName.CHECK_REPORT:
            return check_instance.check_report(args["table"], args["module"], args["version"], args["instance"])
        case _:
            return {
                "error": f"no such tool: {name}",
                "available": [tool.value for tool in ToolName],
            }


def parse_arguments(pairs: list[str]) -> dict[str, Any]:
    """`key=value` pairs into the arguments object a tool call carries.

    `null` is spelled out, because that is what the schemas offer for an unpinned module
    version and an empty string would be matched on literally. Everything else stays a
    string: every property in these schemas is one.
    """
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"arguments are key=value pairs; got {pair!r}")
    return {key: None if value == "null" else value for key, value in (pair.split("=", 1) for pair in pairs)}


if __name__ == "__main__":
    argv = sys.argv[1:]
    if not argv:
        # The definitions, so what the model will be shown can be read before it is.
        print(json.dumps({"tools": list(TOOLS)}, ensure_ascii=False, indent=2))
    else:
        # Through dispatch rather than the function behind it, so this is the path a tool
        # call takes - and json.dumps with no `default=` is the host's own serialisation,
        # which an answer carrying a date would fail.
        print(json.dumps(dispatch(argv[0], parse_arguments(argv[1:])), ensure_ascii=False, indent=2))
