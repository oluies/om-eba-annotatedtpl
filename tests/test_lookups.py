"""Resolving a warehouse column name, and the two DPM lookups.

The column-name split is the one piece of parsing everything else depends on: landing one
row off yields a correct-looking description of the wrong datapoint, and nothing detects
it. So the shapes it must and must not match are pinned here.
"""

import ast
import csv
import datetime
import decimal
import json
import re
import textwrap
from pathlib import Path
from typing import Any

import duckdb
import pytest

import agent_tools
import dpm_lookup
import pay42_lookup
from conftest import REPO, needs_dpm2, needs_store

# --- the column name -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "template", "row", "col"),
    [
        ("Y0101_r0010_c0010", "Y0101", "0010", "0010"),
        ("B0101_r999_c0020", "B0101", "999", "0020"),  # a DORA row is a record ordinal
        ("B9901_r0040_c0030", "B9901", "0040", "0030"),  # except B_99.01, which is fixed
    ],
)
def test_a_datapoint_column_splits_into_its_coordinates(name, template, row, col):
    parts = pay42_lookup.split_column_name(name)
    assert parts is not None
    assert (parts["prefix"] + parts["major"] + parts["minor"], parts["row"], parts["col"]) == (template, row, col)


@pytest.mark.parametrize(
    "name",
    ["Period_SK", "Company_BK", "Taxonomy_Name", "Y0101_r0010", "Y0101_c0010", "Y0101_r0010_c001", "", "Open_Axis_1"],
)
def test_warehouse_context_columns_do_not_split(name):
    """They carry no framework meaning, so resolving one at all would be the bug."""
    assert pay42_lookup.split_column_name(name) is None


# --- the rules the lookup hands an agent -----------------------------------------------


def rule_row(code, sheets, severity="warning", active=True):
    return {
        "rule_code": code,
        "severity": severity,
        "active": active,
        "expression": "{r0020} <= {r0010}",
        "sheets": sheets,
    }


SIX = ["0010", "0020", "0030", "0040", "0050", "0060"]


def test_fold_rules_says_whether_a_rule_is_still_run():
    """The EBA's deactivated list, on every rule rather than only the dead ones: an agent
    reading one entry cannot tell a missing key from a live rule."""
    (live,) = pay42_lookup.fold_rules([rule_row("v1", [""])])
    (dead,) = pay42_lookup.fold_rules([rule_row("v2", [""], active=False)])
    assert live["active"] is True
    assert dead["active"] is False


def test_fold_rules_keeps_the_expression_verbatim():
    """It goes to a model as JSON, not through the sanitiser, so the operators survive."""
    (folded,) = pay42_lookup.fold_rules([rule_row("v1", [""])])
    assert folded["expression"] == "{r0020} <= {r0010}"


def test_fold_rules_drops_a_rule_for_another_variant():
    assert pay42_lookup.fold_rules([rule_row("v1", ["0030"])], variant="0010") == []


def test_fold_rules_keeps_a_rule_with_no_sheet_whatever_the_variant():
    assert len(pay42_lookup.fold_rules([rule_row("v1", [""])], variant="0010")) == 1


def test_fold_rules_says_which_variants_when_it_is_only_some():
    (folded,) = pay42_lookup.fold_rules([rule_row("v1", ["0030"])], variants=SIX)
    assert folded["variants"] == ["0030"]


def test_fold_rules_stays_quiet_when_a_rule_covers_them_all():
    (folded,) = pay42_lookup.fold_rules([rule_row("v1", SIX)], variants=SIX)
    assert "variants" not in folded


# --- the DPM lookups -------------------------------------------------------------------


@needs_dpm2
@pytest.mark.parametrize("name", ["Period_SK", "Y_01", "Y_01_01_01", "", "Taxonomy_Name"])
def test_a_name_that_is_not_a_template_is_refused_at_the_lookup(name):
    """Where the refusal moved to. The old parser decided this itself and got F_12.01.a
    wrong; the key now reduces anything and the database says whether it is a template."""
    answer = dpm_lookup.lookup_dpm_table(name)
    assert not answer["found"]
    assert "No template matching" in answer["message"] or "not a template code" in answer["message"]


def test_cell_code_is_written_as_the_model_writes_it():
    assert dpm_lookup.cell_code("Y_01.01", "0010", "0010", "0010") == "{Y_01.01, r0010, c0010, s0010}"
    assert dpm_lookup.cell_code("B_01.01", "*", "0020") == "{B_01.01, r*, c0020}"


def test_dpm_fold_rules_keeps_one_entry_per_module_version():
    """v09247_s is a warning in 1.1.0 and an error in 1.2.0; that is not a duplicate."""
    rows = [
        {"rule_code": "v09247_s", "severity": "warning", "expression": "a", "module": "PSD_FRP 1.1.0", "active": True},
        {"rule_code": "v09247_s", "severity": "error", "expression": "a", "module": "PSD_FRP 1.2.0", "active": True},
        {"rule_code": "v1", "severity": "warning", "expression": "b", "module": "PSD_FRP 1.1.0", "active": True},
        {"rule_code": "v1", "severity": "warning", "expression": "b", "module": "PSD_FRP 1.2.0", "active": True},
    ]
    folded = dpm_lookup.fold_rules(rows)
    by_code = {(r["rule_code"], r["severity"]): r["modules"] for r in folded}
    assert by_code[("v09247_s", "warning")] == ["PSD_FRP 1.1.0"]
    assert by_code[("v09247_s", "error")] == ["PSD_FRP 1.2.0"]
    # Same severity and expression in both: one entry, both versions on it.
    assert by_code[("v1", "warning")] == ["PSD_FRP 1.1.0", "PSD_FRP 1.2.0"]


def test_the_dpm_lookups_say_so_when_the_database_is_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(dpm_lookup, "DB", tmp_path / "nothing.duckdb")
    answer = dpm_lookup.lookup_dpm_table("Y_01_01")
    assert answer["found"] is False
    assert "fetch_dpm2.py" in answer["message"]
    assert dpm_lookup.lookup_dpm_cell("Y_01_01", "0010", "0010", "0010")["found"] is False


# --- dispatch --------------------------------------------------------------------------


def test_dispatch_names_what_it_has_for_an_unknown_tool():
    answer = agent_tools.dispatch("no_such_tool", "{}")
    assert "no such tool" in answer["error"]
    assert "lookup_datapoint" in answer["available"]


@pytest.mark.parametrize("arguments", ["{not json", "", "1" * 4400])
def test_dispatch_survives_arguments_that_are_not_usable_json(arguments):
    """A 4300-digit integer trips CPython's conversion limit with a plain ValueError,
    which a handler written for JSONDecodeError alone would have let escape."""
    assert "not usable JSON" in agent_tools.dispatch("lookup_datapoint", arguments)["error"]


def test_dispatch_takes_a_dict_as_readily_as_a_string(monkeypatch):
    monkeypatch.setattr(dpm_lookup, "DB", dpm_lookup.DB.with_name("absent.duckdb"))
    for arguments in ({"table": "Y_01_01"}, json.dumps({"table": "Y_01_01"})):
        assert agent_tools.dispatch("lookup_dpm_table", arguments)["found"] is False


def registered_names() -> set[str]:
    """The names TOOLS actually offers the model.

    The definitions are plain literal dicts, so ty infers one wide union for their
    values: `"type": "function"` sits beside the `function` object, and inside that,
    `name` sits beside `strict` and the parameter schema. Hence the isinstance to reach
    the function object and the str() to read its name - a second subscript, or an
    unguarded one, is what ty rejects.
    """
    functions = [tool["function"] for tool in agent_tools.TOOLS]
    return {str(f["name"]) for f in functions if isinstance(f, dict)}


def test_every_registered_tool_is_dispatchable():
    """A definition registered but not dispatched is a turn the model cannot recover from."""
    names = registered_names()
    assert len(names) == len(agent_tools.TOOLS), "every definition must carry a distinct name"
    assert names <= {name.value for name in agent_tools.ToolName}


# --- against the real stores ------------------------------------------------------------


@needs_store
def test_a_real_column_resolves_with_its_rules():
    answer = pay42_lookup.lookup_datapoint("Y0101_r0010_c0010", "0010")
    assert answer["found"] is True
    assert answer["common"]["table_name"] == "Y_01_01"
    assert answer["validation_rules"], "the store has rules; the lookup should return them"


@needs_store
def test_a_context_column_is_refused_rather_than_guessed():
    answer = pay42_lookup.lookup_datapoint("Period_SK")
    assert answer["found"] is False
    assert "warehouse context" in answer["message"]


@needs_dpm2
def test_a_corep_template_resolves_even_though_the_pack_does_not_cover_it():
    answer = dpm_lookup.lookup_dpm_table("C_01.00")
    assert answer["found"] is True
    assert answer["rows"], "C_01.00 has rows in the model"
    assert any(m["framework"].startswith("COREP") or m["module"].startswith("COREP") for m in answer["modules"])


@needs_dpm2
def test_a_cell_with_a_sheet_axis_needs_its_sheet():
    missing = dpm_lookup.lookup_dpm_cell("Y_01_01", "0010", "0010")
    assert missing["found"] is False
    assert "sheet axis" in missing["message"]
    assert dpm_lookup.lookup_dpm_cell("Y_01_01", "0010", "0010", "0010")["found"] is True


# --- the three tools for querying a template's structure --------------------------------


@pytest.mark.parametrize(
    ("spelling", "resolved"),
    [
        ("F_12.01.a", "F1201A"),
        ("F1201A", "F1201A"),
        ("F 12.01.a", "F1201A"),
        ("f_12_01_a", "F1201A"),
        ("F_04.04.1", "F04041"),
        ("F04041", "F04041"),
        ("Y_01_01", "Y0101"),
        ("C_01.00", "C0100"),
    ],
)
def test_every_spelling_of_a_code_reduces_to_one_key(spelling, resolved):
    """The regex this replaced could not read F_12.01.a at all: it wanted exactly two pairs
    of digits and nothing after them, so a FINREP variant suffix was 'not a template code'."""
    assert dpm_lookup.code_key(spelling) == resolved


def test_a_context_column_reduces_to_something_no_template_matches():
    assert dpm_lookup.code_key("Period_SK") == "PERIODSK"


def test_the_warehouse_column_name_is_the_shape_a_warehouse_uses():
    assert dpm_lookup.warehouse_name("F_04.04.1", "0040", "0015") == "F04041_r0040_c0015"
    assert dpm_lookup.warehouse_name("Y_01.01", "0010", "0010") == "Y0101_r0010_c0010"


@needs_dpm2
def test_a_template_breaks_down_by_the_dimensions_a_hand_written_hierarchy_encodes():
    """F_04.04.1 is the template the gist maintains a structure.yaml for. The counterparty
    breakdown it maps by hand is a dimension of the model."""
    answer = dpm_lookup.lookup_dpm_dimensions("F04041")
    assert answer["found"] and answer["table"] == "F_04.04.1"
    by_name = {d["dimension"]: {m["member"] for m in d["members"]} for d in answer["dimensions"]}
    assert "Counterparty sector" in by_name
    assert {"Credit institutions", "Households", "General governments"} <= by_name["Counterparty sector"]
    assert "Type of financial instruments" in by_name


@needs_dpm2
def test_a_member_resolves_to_the_cells_that_make_up_the_aggregate():
    answer = dpm_lookup.lookup_dpm_cells("F04041", "Counterparty sector", "Credit institutions")
    assert answer["found"]
    assert len(answer["cells"]) == len(answer["datapoints"]) == 24
    assert "F04041_r0040_c0015" in {c["warehouse_column"] for c in answer["cells"]}
    # The same member in two blocks of the template, with the same row label in each.
    assert sorted({c["row_code"] for c in answer["cells"]}) == ["0040", "0100"]


@needs_dpm2
def test_a_member_is_matched_without_regard_to_case_or_trailing_space():
    """The model's item names carry trailing spaces inconsistently - the member on these
    cells is "Credit institutions " - so an exact match found nothing for a name copied
    straight out of lookup_dpm_dimensions."""
    loose = dpm_lookup.lookup_dpm_cells("f04041", "counterparty sector", "  credit institutions  ")
    assert loose["found"]
    assert len(loose["cells"]) == 24


@needs_dpm2
def test_a_member_that_does_not_exist_says_so_and_says_where_to_look():
    answer = dpm_lookup.lookup_dpm_cells("F04041", "Counterparty sector", "Martians")
    assert not answer["found"]
    assert "lookup_dpm_dimensions" in answer["message"]


@needs_dpm2
def test_the_sums_of_f_12_01_a_including_the_column_that_differs():
    answer = dpm_lookup.lookup_dpm_sums("F1201A", "FINREP9", "3.3.0")
    assert answer["roots"] == ["0520"], "0520 is the total nothing else breaks down into"
    by_rule = {s["rule_code"]: s for s in answer["sums"]}
    # The same total, two rules: one column of twelve leaves the POCI row out.
    assert by_rule["v5051_m"]["addend_rows"] == ["0010", "0180", "0360", "0600"]
    assert by_rule["v09604_m"]["addend_rows"] == ["0010", "0180", "0360"]
    assert by_rule["v09604_m"]["columns"] == ["0020"]
    assert len(by_rule["v5051_m"]["columns"]) == 11


@needs_dpm2
def test_the_sums_are_scoped_to_a_module_version():
    """A rule code is reissued per module version, so an unscoped answer would mix them."""
    assert len(dpm_lookup.lookup_dpm_sums("Y_01_01", "PSD_FRP", "1.1.0")["sums"]) == 18


@needs_dpm2
def test_a_module_whose_rules_are_not_arithmetic_answers_nothing_rather_than_guessing():
    answer = dpm_lookup.lookup_dpm_sums("B_99_01", "DORA", "1.1.0")
    assert answer["sums"] == []
    assert "not arithmetic" in answer["message"] or "No sum rule" in answer["message"]


NEW_DPM_TOOLS = {
    "lookup_dpm_dimensions",
    "lookup_dpm_cells",
    "lookup_dpm_sums",
    "check_report",
    "lookup_dpm_datapoint",
    "lookup_dpm_property",
    "explain_report",
    "lookup_dpm_rule",
    "lookup_dpm_rules",
}


def test_the_three_new_tools_are_dispatchable_whether_or_not_they_are_registered():
    """TOOLS carries the DPM tools only when the database is there, so asserting they are
    in it needs the guard below. dispatch knows them either way, which is the property that
    matters: a host that registered them before the file moved gets an explanation."""
    assert {name.value for name in agent_tools.ToolName} >= NEW_DPM_TOOLS
    for name in sorted(NEW_DPM_TOOLS):
        answer = agent_tools.dispatch(
            name,
            {
                "table": "F1201A",
                "module": "FINREP9",
                "version": "3.3.0",
                "dimension": "Counterparty sector",
                "member": "Credit institutions",
            },
        )
        assert "no such tool" not in str(answer)


@needs_dpm2
def test_the_three_new_tools_are_registered_when_the_database_is_there():
    names = registered_names()
    assert names >= NEW_DPM_TOOLS
    assert names <= {name.value for name in agent_tools.ToolName}


# --- two queries must not share one name -----------------------------------------------


def overwritten_at_module_level(source: str) -> set[str]:
    """Top-level names rebound to a value that does not derive from the old one.

    The second binding silently wins, so two different queries under one name is a bug no
    amount of exercising either caller reveals - both callers get the survivor. That is
    how DIMENSIONS_SQL shipped twice, with lookup_dpm_cell passing a VariableVID to a
    query filtering on TableVID and getting an empty list back.

    Extending a name from itself - `X = (*X, "more")`, with a comment saying why - is not
    that bug: nothing is lost. So a rebinding counts only when the new value never reads
    the name, which is what makes the old value unreachable.
    """
    overwritten: set[str] = set()
    bound: set[str] = set()
    for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign):
            continue
        reads = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
        for target in (t for t in node.targets if isinstance(t, ast.Name)):
            if target.id in bound and target.id not in reads:
                overwritten.add(target.id)
            bound.add(target.id)
    return overwritten


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("A = 1\nA = 2\n", {"A"}),
        ("A = 1\nA = (*A, 2)\n", set()),  # extended from itself, nothing lost
        ("A = 1\nB = 2\n", set()),
        ("A = B = 1\nB = 2\n", {"B"}),
    ],
)
def test_the_rebinding_detector_separates_losing_a_value_from_extending_one(source, expected):
    assert overwritten_at_module_level(source) == expected


@pytest.mark.parametrize("module", [dpm_lookup, pay42_lookup, agent_tools])
def test_no_module_level_name_is_overwritten(module):
    path = Path(module.__file__)
    assert overwritten_at_module_level(path.read_text()) == set(), f"{path.name} loses a value"


@needs_dpm2
def test_a_cell_carries_its_own_dimension_members():
    """The members of one cell, not of its template: seven for this one, and the query is
    keyed on the cell's VariableVID. An empty list here is the collision above."""
    answer = dpm_lookup.lookup_dpm_cell("F 12.01.a", "0015", "0010")
    assert answer["found"] is True
    members = {row["dimension"]: row["member"] for row in answer["dimensions"]}
    assert members, "a reportable cell has dimension members"
    assert members["Counterparty sector"] == "Central banks and credit institutions"
    assert members["Calculation method"] == "Accumulated"


@needs_dpm2
def test_a_cell_and_its_table_answer_different_questions():
    """lookup_dpm_dimensions counts cells per member across the template; lookup_dpm_cell
    names the members of one cell. The two must not return the same shape."""
    cell = dpm_lookup.lookup_dpm_cell("F 12.01.a", "0015", "0010")
    table = dpm_lookup.lookup_dpm_dimensions("F 12.01.a", "FINREP9")
    assert set(cell["dimensions"][0]) == {"dimension", "member", "definition"}
    assert set(table["dimensions"][0]) == {"dimension", "members"}
    assert "cells" in table["dimensions"][0]["members"][0]


# --- a host serialises what dispatch returns -------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime.date(2022, 12, 31), "2022-12-31"),
        (datetime.datetime(2022, 12, 31, 9, 30), "2022-12-31T09:30:00"),
        (decimal.Decimal("1.5"), 1.5),
        ({"a": [datetime.date(2026, 3, 30)]}, {"a": ["2026-03-30"]}),
        (("x", 1), ["x", 1]),
        ({"keep": None, "flag": True, "n": 3}, {"keep": None, "flag": True, "n": 3}),
    ],
)
def test_only_what_json_refuses_is_converted(value, expected):
    assert agent_tools.jsonable(value) == expected
    json.dumps(agent_tools.jsonable(value))


@needs_dpm2
def test_every_dpm_answer_survives_a_plain_json_dumps():
    """A host hands the answer back to the model with json.dumps and no `default=`. The
    DPM's module validity window arrives from DuckDB as two dates, which raises there -
    losing the turn rather than the answer."""
    calls = {
        "lookup_dpm_table": {"table": "F 12.01.a"},
        "lookup_dpm_cell": {"table": "F 12.01.a", "row": "0015", "column": "0010", "sheet": None},
        "lookup_dpm_dimensions": {"table": "F 12.01.a", "module": "FINREP9", "version": None},
    }
    for name, args in calls.items():
        answer = agent_tools.dispatch(name, args)
        assert answer["found"] is True, name
        json.dumps(answer)


# --- a null version must still scope the recursive query -------------------------------


@needs_dpm2
def test_sums_without_a_version_resolve_to_one_and_say_which():
    """A null version left the recursive query scoped to every version of the module at
    once: over two minutes for FINREP9, against 0.05s for one. It also left the caller
    unable to tell which framework it had been answered about."""
    newest = dpm_lookup.lookup_dpm_sums("F 12.01.a", "FINREP9")
    assert newest["found"] is True
    assert newest["module"] == "FINREP9"
    assert newest["taxonomy_version"], "the answer must name the version it resolved to"
    assert newest["dpm_release"], "and the DPM version that one belongs to"
    assert newest["do_not_use"] is False, "newest must not resolve to a version nobody reports under"
    pinned = dpm_lookup.lookup_dpm_sums("F 12.01.a", "FINREP9", newest["taxonomy_version"])
    assert newest["sums"] == pinned["sums"]


@needs_dpm2
def test_a_template_in_a_module_carries_the_module_version_it_was_found_in():
    with dpm_lookup._connect() as con:
        found = dpm_lookup._table_version(con, "F 12.01.a", "FINREP9")
    assert found["module_version"]


# --- trying a tool from a shell --------------------------------------------------------


@pytest.mark.parametrize(
    ("pairs", "expected"),
    [
        (["table=F 12.01.a", "module=FINREP9"], {"table": "F 12.01.a", "module": "FINREP9"}),
        (["version=null"], {"version": None}),  # what the schemas offer for "newest"
        (["member=Credit institutions"], {"member": "Credit institutions"}),
        (["expression=a=b"], {"expression": "a=b"}),  # split once: a value may carry one
        ([], {}),
    ],
)
def test_key_value_arguments_become_a_tool_call(pairs, expected):
    assert agent_tools.parse_arguments(pairs) == expected


def test_an_argument_without_a_value_is_refused_rather_than_guessed():
    with pytest.raises(SystemExit, match="key=value"):
        agent_tools.parse_arguments(["table"])


# --- the enum, the arms and the definitions must agree ---------------------------------


def tool_names_named_in(source: str) -> set[str]:
    """Every `ToolName.X` the module mentions, by member name."""
    return {
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ToolName"
    }


def test_every_tool_name_has_an_arm_and_every_arm_a_name():
    """A tool lives in the enum, in a `case` arm and in TOOLS. Removing it from the enum
    alone is the half-edit that hurts: match evaluates arms in order, so the first arm
    naming a member that is gone raises AttributeError and every tool dispatched after it
    fails with `type object 'ToolName' has no attribute ...`, however healthy it is."""
    named = tool_names_named_in(Path(agent_tools.__file__).read_text())
    assert named == {member.name for member in agent_tools.ToolName}


def test_dropping_a_member_but_not_its_arm_is_what_the_test_above_catches():
    """The failure reproduced: an arm outliving its member takes the later tools with it."""
    source = textwrap.dedent("""
        class ToolName:
            A = "a"

        def run(name):
            match name:
                case ToolName.B:
                    return 1
    """)
    assert tool_names_named_in(source) == {"B"}


@needs_dpm2
@pytest.mark.parametrize(
    ("call", "args"),
    [
        (dpm_lookup.lookup_dpm_table, ("F 12.01.a",)),
        (dpm_lookup.lookup_dpm_cell, ("F 12.01.a", "0015", "0010")),
        (dpm_lookup.lookup_dpm_dimensions, ("F 12.01.a", "FINREP9")),
        (dpm_lookup.lookup_dpm_sums, ("F 12.01.a", "FINREP9")),
    ],
)
def test_a_lookup_reached_past_dispatch_is_serialisable_too(call, args):
    """A host that imports the lookups rather than the dispatcher gets no conversion from
    jsonable(), so the module's validity window is cast to a string in the query itself.
    Reported as `TypeError: Object of type date is not JSON serializable` from inside a
    chainlit handler's json.dumps."""
    json.dumps(call(*args), ensure_ascii=False)


# --- reading a report back to the model ------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("dp1010005012", 1010005012),
        ("DP152217", 152217),
        ("152217", 152217),
        (152217, 152217),
        ("  dp152217 ", 152217),
        ("d152217", 152217),  # the prefix the taxonomy writes is optional either way
        ("dp", None),
        ("F_04.04.1", None),
        ("", None),
    ],
)
def test_a_reported_datapoint_id_is_read_with_or_without_its_prefix(given, expected):
    assert dpm_lookup.datapoint_id(given) == expected


@needs_dpm2
def test_a_datapoint_resolves_to_the_cell_it_is():
    answer = dpm_lookup.lookup_dpm_datapoint("dp152217")
    assert answer["found"] is True
    cell = answer["cells"][0]
    assert cell["table_code"] == "F_04.04.1"
    assert (cell["row_code"], cell["column_code"]) == ("0040", "0010")
    assert cell["row_label"] == "Credit institutions"
    assert {m["module"] for m in answer["modules"]} == {"FINREP9", "FINREP9DP"}


@needs_dpm2
def test_an_id_above_the_release_says_newer_release_rather_than_nothing():
    """An empty answer cannot tell a caller whether the id is wrong or the file is newer,
    and that is the whole question when a report will not resolve.

    The id to ask for is read out of the database rather than written here: dp1010005012
    is above 4.2.1's highest and below 4.4's, so a fixed one tests the release and not the
    behaviour, and this suite is run against whichever DPM2_DB points at."""
    highest = dpm_lookup.lookup_dpm_datapoint("dp999999999")["max_datapoint"]
    answer = dpm_lookup.lookup_dpm_datapoint(highest + 1)
    assert answer["found"] is False
    assert answer["max_datapoint"] < highest + 1
    assert "newer release" in answer["message"]


@needs_dpm2
def test_an_id_within_range_is_not_blamed_on_the_release():
    answer = dpm_lookup.lookup_dpm_datapoint("dp999999999")
    assert answer["found"] is False
    assert "newer release" not in answer["message"]


@needs_dpm2
@pytest.mark.parametrize(
    ("code", "property_name"),
    [
        ("qGDF", "Name of Holding entity"),
        ("qBBE", "Location of activity"),
        ("ei1452", "Country where a service/activity is provided"),
    ],
)
def test_a_report_column_header_resolves_to_its_property(code, property_name):
    """The headers of the EBA's own sample file. They are property codes, and they live
    in the model rather than only in the taxonomy files."""
    answer = dpm_lookup.lookup_dpm_property(code)
    assert answer["found"] is True
    assert answer["properties"][0]["property"] == property_name


@needs_dpm2
def test_a_property_code_carries_the_releases_it_was_current_in():
    """A code is release-scoped: x21 through release 4.2, qx2013 after it. A header that
    resolves to nothing is more often the wrong release than the wrong file."""
    answer = dpm_lookup.lookup_dpm_property("qGDF")
    assert answer["properties"][0]["from_release"] == "4.0"
    assert answer["properties"][0]["until_release"] is None


@needs_dpm2
def test_a_key_header_carries_the_property_a_report_heads_its_column_with():
    """An open table is keyed on the headers the model marks IsKey, and their property
    codes are what a report writes beside datapoint and factValue."""
    answer = dpm_lookup.lookup_dpm_table("B_01.01")
    headers = answer["columns"] + answer["rows"]
    keys = [header for header in headers if header["is_key"]]
    assert keys, "every DORA template is keyed"
    assert all(header["property_code"] for header in keys)
    assert {header["property_code"] for header in keys} == {"ERI"}


@needs_dpm2
def test_a_header_appears_once_however_often_its_property_has_been_recoded():
    """The join to ItemCategory was unscoped, and 233 properties carry more than one code
    across releases, so a header came back once per code it had ever had - 11022
    duplicated headers, each putting a retired code into what a report is compared
    against. EndReleaseID IS NULL is the code in force, and there is exactly one."""
    for table in ("B_01.01", "F_04.04.1", "F_12.01.a", "Y_01_01"):
        answer = dpm_lookup.lookup_dpm_table(table)
        for axis in ("rows", "columns", "sheets"):
            codes = [header["code"] for header in answer[axis]]
            assert len(codes) == len(set(codes)), f"{table} {axis} repeats a header"


# --- a validation outcome, back to the rule --------------------------------------------


@needs_dpm2
def test_a_rule_code_is_one_rule_per_module_version():
    """A validation report names a code and a failing cell. v0174_m is the same check in
    every COREP_OF version that has it and an error in two of them and a warning in the
    third, so an outcome means nothing until the version it was raised under is known."""
    answer = dpm_lookup.lookup_dpm_rule("v0174_m")
    assert answer["found"] is True
    assert answer["tables"] == ["C_01.00"]
    by_version = {scope["taxonomy_version"]: scope for scope in answer["scopes"]}
    assert {scope["module"] for scope in answer["scopes"]} == {"COREP_OF"}
    assert by_version["3.1.0"]["severity"] == "error"
    assert by_version["4.1.0"]["severity"] == "warning"
    assert "not the same in all of them" in answer["message"]


@needs_dpm2
def test_a_rule_carries_the_cells_it_names_and_when_it_starts_applying():
    """The DPM resolved every leaf of the expression to a location, so the cells are a
    join rather than a parse of the DPM-XL in `expression`."""
    scope = dpm_lookup.lookup_dpm_rule("v0174_m")["scopes"][0]
    assert scope["from_submission_date"] == "2023-06-30"
    assert {(cell["row_code"], cell["column_code"]) for cell in scope["cells"]} == {
        ("0070", "0010"),
        ("0080", "0010"),
        ("0090", "0010"),
        ("0091", "0010"),
    }
    assert "{r0070} = {r0080}" in scope["expression"]


@needs_dpm2
@pytest.mark.parametrize("given", ["v23845_h", "V23845_H", "  v23845_h  "])
def test_a_rule_code_is_matched_however_it_is_written(given):
    """It arrives pasted out of a validation report, with whatever case and spacing."""
    assert dpm_lookup.lookup_dpm_rule(given)["tables"] == ["F_12.01.a"]


@needs_dpm2
def test_an_unknown_rule_code_points_at_the_release():
    """A rule retired before this release, or added after it, is simply not here - which
    is a different thing from a mistyped code and the answer says so."""
    answer = dpm_lookup.lookup_dpm_rule("v9999_x")
    assert answer["found"] is False
    assert "check the release before the code" in answer["message"]


def test_the_rule_lookup_is_dispatchable_and_says_what_is_missing(monkeypatch):
    monkeypatch.setattr(dpm_lookup, "DB", dpm_lookup.DB.with_name("absent.duckdb"))
    answer = agent_tools.dispatch("lookup_dpm_rule", {"rule_code": "v0174_m"})
    assert answer["found"] is False
    assert "fetch_dpm2" in answer["message"]


@needs_dpm2
def test_every_rule_that_reaches_a_template_is_listed_with_what_it_touches():
    answer = dpm_lookup.lookup_dpm_rules("C01.00", "COREP_OF")
    assert answer["found"] is True
    assert (answer["module"], answer["dpm_release"]) == ("COREP_OF", "4.2")
    by_code = {rule["rule_code"]: rule for rule in answer["rules"]}
    assert by_code["v0174_m"]["rows"] == ["0070", "0080", "0090", "0091"]
    assert by_code["v0174_m"]["columns"] == ["0010"]
    assert by_code["v0174_m"]["tables"] == ["C_01.00"]
    assert sum(answer["severities"].values()) == len(answer["rules"])


@needs_dpm2
def test_a_rule_is_found_through_a_module_the_template_does_not_belong_to():
    """COREP_LE contains no C_01.00 and still checks four of its cells. Resolving the
    template inside the module would have hidden exactly those - the cross-return checks
    a reader is least likely to know about."""
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_LE")
    assert answer["found"] is True
    assert {rule["rule_code"] for rule in answer["rules"]} == {"v0655_m", "v0656_m", "v6258_m", "v6259_m"}
    assert all(rule["rows"] == ["0015"] for rule in answer["rules"])


@needs_dpm2
def test_a_rule_reaching_another_template_says_which():
    """The locations in other templates have to survive the grouping, or a cross-return
    check reads as a local one: v0655_m multiplies a C_01.00 row by a C_28.00 column."""
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_LE")
    by_code = {rule["rule_code"]: rule for rule in answer["rules"]}
    assert by_code["v0655_m"]["tables"] == ["C_01.00", "C_28.00"]
    assert by_code["v6258_m"]["tables"] == ["C_01.00", "C_29.00"]


@needs_dpm2
@pytest.mark.parametrize(
    ("module", "version", "phrase"),
    [
        ("NOSUCH", None, "No module 'NOSUCH'"),
        ("NOSUCH", "4.1.0", "No module 'NOSUCH' taxonomy version '4.1.0'"),
        ("COREP_OF", "4.1", "No module 'COREP_OF' taxonomy version '4.1'"),  # a version, mistyped
        ("DORA", None, "No rule of this module version"),
    ],
)
def test_the_rules_lookup_separates_a_wrong_module_from_an_unchecked_template(module, version, phrase):
    """A version taken on trust turned a typo into found: true with no rules and the
    message "no rule of this module version names a cell of this template" - a confident
    claim that a template is unchecked, which is the one answer this must not invent."""
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", module, version)
    assert phrase in answer["message"]
    assert answer.get("rules", []) == []


@needs_dpm2
def test_a_version_that_exists_is_used_as_given():
    pinned = dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_OF", "3.1.0")
    assert (pinned["module"], pinned["taxonomy_version"], pinned["dpm_release"]) == ("COREP_OF", "3.1.0", "3.4")
    assert pinned["rules"], "3.1.0 has rules for this template"
    assert pinned["rules"] != dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_OF", "4.1.0")["rules"]


# --- the taxonomy version is not the DPM version ---------------------------------------


@needs_dpm2
def test_a_module_version_carries_both_versions_and_the_dpm_one_is_the_release():
    """The usual confusion, and the model's own column names invite it: VersionNumber is
    the module's taxonomy version, and the DPM version is the release it was introduced
    in. FINREP9 3.3.0 is DPM 4.2; FINREP9DP 1.1.0 is DPM 4.2.1."""
    modules = {(m["module"], m["taxonomy_version"]): m for m in dpm_lookup.lookup_dpm_table("F_12.01.a")["modules"]}
    assert modules[("FINREP9", "3.1.0")]["dpm_release"] == "3.4"
    assert modules[("FINREP9", "3.2.0")]["dpm_release"] == "4.0"
    assert modules[("FINREP9", "3.3.0")]["dpm_release"] == "4.2"
    assert modules[("FINREP9DP", "1.1.0")]["dpm_release"] == "4.2.1"


@needs_dpm2
def test_a_module_version_that_covers_no_reporting_period_is_marked():
    """FromReferenceDate = ToReferenceDate means it was published and superseded without
    ever covering a period, so nothing is reported under it - 43 of the 165 module
    versions in release 4.4. An answer that does not say so invites a description written
    against a version no one files."""
    modules = {(m["module"], m["taxonomy_version"]): m for m in dpm_lookup.lookup_dpm_table("F_12.01.a")["modules"]}
    assert modules[("FINREP9", "3.2.0")]["do_not_use"] is True
    assert modules[("FINREP9DP", "1.0.0")]["do_not_use"] is True
    assert modules[("FINREP9", "3.3.0")]["do_not_use"] is False


@needs_dpm2
def test_the_newest_version_is_one_that_is_actually_reported_under():
    """ "Newest" resolving to a version nobody files is worse than refusing: it is a
    confident answer about a module version that never applied."""
    for table, module in (("F_12.01.a", "FINREP9"), ("C_01.00", "COREP_OF")):
        assert dpm_lookup.lookup_dpm_sums(table, module)["do_not_use"] is False
        assert dpm_lookup.lookup_dpm_rules(table, module)["do_not_use"] is False


@needs_dpm2
def test_a_rule_scope_names_the_dpm_release_as_well():
    scopes = dpm_lookup.lookup_dpm_rule("v0174_m")["scopes"]
    by_version = {scope["taxonomy_version"]: scope for scope in scopes}
    assert by_version["3.1.0"]["dpm_release"] == "3.4"
    assert by_version["4.1.0"]["dpm_release"] == "4.2"
    assert all(scope["do_not_use"] is False for scope in scopes)


# --- asking by DPM release -------------------------------------------------------------


@needs_dpm2
@pytest.mark.parametrize(
    ("release", "taxonomy"),
    [("3.4", "3.1.0"), ("3.5", "3.1.0"), ("4.0", "3.2.0"), ("4.1", "3.2.0"), ("4.2", "3.3.0"), ("4.2.1", "3.3.0")],
)
def test_a_dpm_release_resolves_to_the_taxonomy_version_it_shipped(release, taxonomy):
    """A module version is in force from the release that introduced it until the one
    that replaced it, so a release in between resolves to the same module version - DPM
    3.5 still has FINREP9 3.1.0, and 4.1 still has 3.2.0."""
    answer = dpm_lookup.lookup_dpm_sums("F 12.01.a", "FINREP9", dpm_release=release)
    assert answer["taxonomy_version"] == taxonomy


@needs_dpm2
def test_a_release_that_shipped_an_unusable_version_says_so_rather_than_substituting():
    """DPM 4.0 shipped FINREP9 3.2.0, which covers no reporting period. Answering 3.3.0
    instead would be a nicer answer to a different question."""
    answer = dpm_lookup.lookup_dpm_sums("F 12.01.a", "FINREP9", dpm_release="4.0")
    assert (answer["taxonomy_version"], answer["do_not_use"]) == ("3.2.0", True)


@needs_dpm2
def test_both_numbers_at_once_is_two_questions():
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_OF", version="4.1.0", dpm_release="4.2")
    assert answer["found"] is False
    assert "pass one" in answer["message"]


@needs_dpm2
@pytest.mark.parametrize(
    ("module", "release", "phrase"),
    [
        ("FINREP9", "9.9", "No DPM release '9.9' in this copy"),
        ("DORA", "3.4", "not in DPM release '3.4'"),
    ],
)
def test_a_release_that_is_not_there_is_distinguished_from_a_module_that_is_not_in_it(module, release, phrase):
    """One means fetch another release; the other means the module did not exist yet."""
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", module, dpm_release=release)
    assert phrase in answer["message"]


@needs_dpm2
@pytest.mark.parametrize(
    ("release", "rules", "modules"),
    [(None, 6, 5), ("3.5", 4, 1), ("4.0", 3, 1), ("4.2", 3, 2)],
)
def test_a_cell_asked_of_one_release_carries_only_that_release_s_rules(release, rules, modules):
    """Unscoped, F_04.04.1 r0090 c0010 comes back with six rules spread over five module
    versions of two modules - every version the database carries, folded together. Anyone
    holding a report filed under 4.0 is being shown three rules that do not apply to it."""
    answer = dpm_lookup.lookup_dpm_cell("F_04.04.1", "0090", "0010", None, release)
    assert answer["found"] is True
    assert answer["dpm_release"] == release, "the answer says which release it answered for"
    assert len(answer["validation_rules"]) == rules
    assert len({m for rule in answer["validation_rules"] for m in rule["modules"]}) == modules


@needs_dpm2
def test_a_release_also_decides_which_version_of_the_template_is_read():
    """Not only the rules: C_02.00 had a cell at r0010/c0010 in release 3.4 and does not
    in 4.0, so the release has to reach the template version too or the cell is reported
    missing from a release that has it."""
    assert dpm_lookup.lookup_dpm_cell("C_02.00", "0010", "0010", None, "3.4")["found"] is True
    for newer in (None, "4.0", "4.2"):
        answer = dpm_lookup.lookup_dpm_cell("C_02.00", "0010", "0010", None, newer)
        assert answer["found"] is False, newer
        assert "No cell" in answer["message"]


@needs_dpm2
def test_a_cell_asked_of_a_release_that_is_not_here_is_refused_rather_than_emptied():
    """The failure that matters: a release the download does not carry matches no module
    version, so a silent answer would be every rule reported as not reaching the cell."""
    answer = dpm_lookup.lookup_dpm_cell("F_04.04.1", "0090", "0010", None, "9.9")
    assert answer["found"] is False
    assert "No DPM release '9.9' in this copy" in answer["message"]
    assert "fetch_dpm2.py" in answer["message"]


def test_what_is_said_about_an_open_sheet_axis_is_said_only_when_there_is_one():
    """Pure, so it is pinned here rather than through a query: a fixed sheet axis gets no
    sentence at all, and a sheet named against an open one gets the second."""
    assert dpm_lookup.about_the_sheet("Y_01.01", False, "0010") == []
    assert len(dpm_lookup.about_the_sheet("C_72.00.w", True, None)) == 1
    said = dpm_lookup.about_the_sheet("C_72.00.w", True, "SEK")
    assert len(said) == 2
    assert "reporter's own label" in said[1]


@needs_dpm2
def test_a_cell_on_an_open_sheet_axis_is_found_and_carries_its_rules():
    """The model writes an open sheet axis two ways: the cell is `s*`, and the rule's
    location has no sheet at all. One `sheet or ""` served both, so C_72.00.w - COREP's
    liquid assets, filed per currency - answered either no cell (asked without a sheet) or
    the cell and none of its five rules (asked with `*`). Both halves, now."""
    answer = dpm_lookup.lookup_dpm_cell("C_72.00.w", "0040", "0010", None, "4.2")
    assert answer["found"] is True
    assert answer["cell_code"] == "{C_72.00.w, r0040, c0010, s*}"
    assert answer["open_sheet_axis"] is True
    assert {rule["rule_code"] for rule in answer["validation_rules"]} >= {"v4618_m", "v7686_s"}
    assert "open sheet axis" in answer["message"]


@needs_dpm2
def test_a_sheet_named_against_an_open_axis_is_answered_and_accounted_for():
    """A reporter's own sheet label - a currency - is not a sheet the DPM has, so the
    answer is the same cell either way and says why the label went unused."""
    without = dpm_lookup.lookup_dpm_cell("C_72.00.w", "0040", "0010", None, "4.2")
    named = dpm_lookup.lookup_dpm_cell("C_72.00.w", "0040", "0010", "SEK", "4.2")
    assert named["cell_code"] == without["cell_code"]
    assert len(named["validation_rules"]) == len(without["validation_rules"])
    assert "reporter's own label" in named["message"]


@needs_dpm2
def test_a_fixed_sheet_axis_is_untouched_by_the_open_one():
    """Y_01_01's sheets are the six PAY variants, which are codes the reporter does name."""
    answer = dpm_lookup.lookup_dpm_cell("Y_01_01", "0010", "0010", "0010")
    assert answer["found"] is True
    assert answer["cell_code"] == "{Y_01.01, r0010, c0010, s0010}"
    assert answer["open_sheet_axis"] is False
    assert answer["validation_rules"], "the template has rules at that cell"
    assert "open sheet axis" not in answer["message"]


@needs_dpm2
def test_dispatch_carries_the_release_through_to_the_cell_lookup():
    """A parameter in the schema that the dispatcher drops is the worst shape of this bug:
    the model asks for one release and is answered for all of them, with no sign of it."""
    answer = agent_tools.dispatch(
        "lookup_dpm_cell",
        {"table": "F_04.04.1", "row": "0090", "column": "0010", "sheet": None, "dpm_release": "4.0"},
    )
    assert len(answer["validation_rules"]) == 3


@needs_dpm2
def test_asking_a_template_version_by_module_and_by_release_at_once_is_two_questions():
    """_table_version takes both because its callers differ; answering one of them
    silently would be a version the caller did not ask for."""
    with dpm_lookup._connect() as con, pytest.raises(dpm_lookup.DpmError, match="pass one"):
        dpm_lookup._table_version(con, "C_01.00", module="COREP_OF", dpm_release="4.2")


def tool_schema(tool: Any) -> tuple[str, dict[str, Any], list[str]]:
    """A definition's name, properties and required list, narrowed.

    The definitions are literal dicts, so ty reads their values as one wide union and
    rejects a chain of subscripts - the same narrowing as registered_names().
    """
    function = tool["function"]
    assert isinstance(function, dict)
    parameters = function["parameters"]
    assert isinstance(parameters, dict)
    properties, required = parameters["properties"], parameters["required"]
    assert isinstance(properties, dict) and isinstance(required, list)
    return str(function["name"]), properties, [str(name) for name in required]


def test_every_tool_that_takes_a_version_takes_a_release():
    """The two are alternatives, so a tool offering a version and not a release sends the
    model back to guessing the translation itself. Not the converse: lookup_dpm_cell takes
    a release and no version, because a cell is not asked about per module."""
    for tool in dpm_lookup.DPM_TOOL_DEFINITIONS:
        name, properties, required = tool_schema(tool)
        if "version" in properties:
            assert "dpm_release" in properties, name
        if "dpm_release" in properties:
            assert "dpm_release" in required, name


def test_the_schema_and_the_function_agree_on_what_can_be_asked():
    """A property the function does not take is a tool call that raises TypeError."""
    import inspect

    for tool in dpm_lookup.DPM_TOOL_DEFINITIONS:
        name, properties, _ = tool_schema(tool)
        takes = set(inspect.signature(getattr(dpm_lookup, name)).parameters)
        assert set(properties) <= takes, f"{name}: schema offers {sorted(set(properties) - takes)}"


# --- the EBA's deactivated-rules list, in the model ------------------------------------


def test_a_rule_folds_on_its_activity_as_well_as_its_expression():
    """The EBA deactivates a rule for one module version and leaves it running in
    another, so folding those together would hide which is which."""
    rows = [
        {"rule_code": "v1_m", "severity": "error", "expression": "a = b", "module": "M 1.0", "active": True},
        {"rule_code": "v1_m", "severity": "error", "expression": "a = b", "module": "M 2.0", "active": False},
        {"rule_code": "v1_m", "severity": "error", "expression": "a = b", "module": "M 3.0", "active": True},
    ]
    folded = {(rule["active"], tuple(rule["modules"])) for rule in dpm_lookup.fold_rules(rows)}
    assert folded == {(True, ("M 1.0", "M 3.0")), (False, ("M 2.0",))}


@needs_dpm2
def test_a_deactivated_rule_is_marked_rather_than_dropped():
    """A description naming a deactivated rule tells a reader to satisfy a check nobody
    runs; leaving it out hides that the EBA ever published it. 2928 of 30791 scopes are
    off in DPM 4.4, and six of C_01.00's fifty rules in COREP_OF 4.0.0."""
    answer = dpm_lookup.lookup_dpm_rules("C_01.00", "COREP_OF", dpm_release="4.0")
    off = [rule["rule_code"] for rule in answer["rules"] if not rule["active"]]
    assert "v0190_m" in off
    assert 0 < len(off) < len(answer["rules"])
    assert all("active" in rule for rule in answer["rules"])


@needs_dpm2
def test_a_cell_carries_the_activity_of_each_rule_it_names():
    rules = dpm_lookup.lookup_dpm_cell("C_01.00", "0070", "0010")["validation_rules"]
    assert rules and all("active" in rule for rule in rules)
    assert {rule["rule_code"] for rule in rules} >= {"v0174_m"}


# --- the ids the pack cites ------------------------------------------------------------


def cited(path: str) -> list[dict[str, str]]:
    """The rows of one of the pack's CSVs."""
    with (REPO / path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@needs_dpm2
@pytest.mark.parametrize(
    "path", ["05-datapoints.csv", "source/dpm-dora-1.1.0-datapoints.csv", "source/dpm-psd_frp-1.2.0-datapoints.csv"]
)
def test_every_datapoint_id_the_pack_cites_is_a_datapoint(path):
    """The DPM has two numbers per cell: the datapoint (VariableID), which a reported fact
    names and which does not move between module versions, and the VariableVID, which is
    one version's specification of it and is new at every version. The pack cited the
    VariableVID of PSD_FRP 1.1.0 for all 1830 PAY cells and eight of DORA's 85, so not one
    of those ids resolved. A set membership rather than a lookup each: 1830 connections to
    say the same thing."""
    with dpm_lookup._connect() as con:
        known = {row[0] for row in con.execute("SELECT DISTINCT VariableID FROM VariableVersion").fetchall()}
    cites = [int(row["datapoint_id"]) for row in cited(path)]
    assert cites, f"{path} carries no ids"
    unknown = sorted({dp for dp in cites if dp not in known})
    assert not unknown, f"{len(unknown)} of {len(cites)} are not datapoint ids, e.g. {unknown[:5]}"


@needs_dpm2
def test_a_cited_id_resolves_to_the_cell_it_is_cited_for():
    """Membership is not enough: an id that exists but belongs elsewhere would pass it."""
    rows = {row["column_name"] + "/" + row["variant"]: row for row in cited("05-datapoints.csv")}
    row = rows["Y0101_r0190_c0020/0020"]
    answer = dpm_lookup.lookup_dpm_datapoint(row["datapoint_id"])
    assert answer["found"] is True
    assert answer["cells"][0]["CellCode"] == "{Y_01.01, r0190, c0020, s0020}"
    assert answer["cells"][0]["row_label"] == row["row_label"]


# --- the ids the prose cites -----------------------------------------------------------

ANATOMY = re.compile(
    r"^\s*(?P<template>[A-Z]_\d\d\.\d\d) \( (?P<variant>\d{4}) \)\s+"
    r"R(?P<row>\d{4})\s+C(?P<col>\d{4})\s+(?P<datapoint>\d+)\s*$",
    re.MULTILINE,
)
PROSE_ID = re.compile(r"\b\d{6,}\b")


@needs_dpm2
def test_every_id_the_agent_instructions_cite_is_a_datapoint():
    """The test above covers the generated CSVs. This covers the prose, which is written by
    hand in source/gen_pack.py and so does not move when the data is regenerated: the
    worked example went on citing 3260891, the VariableVID of 437613, long after the CSVs
    had been migrated to VariableIDs. Scoped to this one file deliberately - README.md
    names VariableVIDs on purpose, to explain the distinction."""
    cites = [int(n) for n in PROSE_ID.findall((REPO / "02-agent-instructions.md").read_text(encoding="utf-8"))]
    assert cites, "the agent instructions cite no datapoint id"
    with dpm_lookup._connect() as con:
        known = {row[0] for row in con.execute("SELECT DISTINCT VariableID FROM VariableVersion").fetchall()}
    unknown = sorted({dp for dp in cites if dp not in known})
    assert not unknown, f"{unknown} are not datapoint ids - a VariableVID looks like one"


@needs_dpm2
def test_the_worked_example_resolves_to_the_cell_its_anatomy_claims():
    """Membership is not enough here either. The example once cited an id from another id
    space AND pointed at r0030 while its own prose described r0080, so an agent following
    it would have written a confident description of a different cell."""
    example = ANATOMY.search((REPO / "02-agent-instructions.md").read_text(encoding="utf-8"))
    assert example, "the anatomy of an identifier no longer has the shape this test reads"
    answer = dpm_lookup.lookup_dpm_datapoint(example["datapoint"])
    assert answer["found"] is True, f"{example['datapoint']} is not a datapoint id"
    assert answer["cells"][0]["CellCode"] == (
        f"{{{example['template']}, r{example['row']}, c{example['col']}, s{example['variant']}}}"
    )


def instructions() -> str:
    return (REPO / "02-agent-instructions.md").read_text(encoding="utf-8")


def test_every_id_the_agent_instructions_cite_is_in_the_datapoints_csv():
    """The CI half of the two tests above. The DPM 2.0 database is a 139 MB download and
    gitignored, so on a runner every @needs_dpm2 test skips - including the guards for the
    very drift this file carried. 05-datapoints.csv is committed and holds all 1830 ids, so
    the cheaper question still gets asked everywhere: it would have caught 3260891."""
    cites = {int(n) for n in PROSE_ID.findall(instructions())}
    known = {int(row["datapoint_id"]) for row in cited("05-datapoints.csv")}
    assert cites, "the agent instructions cite no datapoint id"
    assert not cites - known, f"{sorted(cites - known)} are not in 05-datapoints.csv"


def test_the_worked_examples_anatomy_matches_the_datapoints_csv():
    """Keyed on the CSV's own template, row, column and variant rather than on its
    dpm_cell_code: the cell code is written `{Y 03.01, ...}` here and `{Y_03.01, ...}` by
    dpm_lookup, and the four fields say the same thing without anyone normalising a format
    in passing."""
    example = ANATOMY.search(instructions())
    assert example, "the anatomy of an identifier no longer has the shape this test reads"
    by_cell = {
        (row["template"], row["row_code"], row["column_code"], row["variant"]): row["datapoint_id"]
        for row in cited("05-datapoints.csv")
    }
    cell = (example["template"], example["row"], example["col"], example["variant"])
    assert cell in by_cell, f"{cell} is not a cell of 05-datapoints.csv"
    assert by_cell[cell] == example["datapoint"], (
        f"the anatomy cites {example['datapoint']} for {cell}, which carries {by_cell[cell]}"
    )


# --- the EBA's deactivated-rules list, in the shipped CSV -------------------------------


def test_the_rules_file_says_which_rules_are_still_run():
    """`active` is the EBA's own deactivation list. It falls unevenly and that is the
    point: DORA 1.1.0 has 22 of 71 off, PSD_FRP 1.2.0 none of 90. Read from the committed
    CSV, so it holds without the database."""
    rows = cited("09-validation-rules.csv")
    assert rows and "active" in rows[0], "the rules file carries the activity column"
    off = {
        module: len({r["rule_code"] for r in rows if r["module"].startswith(module) and r["active"] != "True"})
        for module in ("DORA", "PSD_FRP")
    }
    every = {
        module: len({r["rule_code"] for r in rows if r["module"].startswith(module)}) for module in ("DORA", "PSD_FRP")
    }
    assert (off["DORA"], every["DORA"]) == (22, 71)
    assert (off["PSD_FRP"], every["PSD_FRP"]) == (0, 90)


def test_the_activity_is_one_value_per_rule():
    """A rule with both states in one module version would mean two rows per cell, and the
    folding would then show the same code twice with nothing to tell them apart."""
    rows = cited("09-validation-rules.csv")
    states: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        states.setdefault((row["module"], row["rule_code"]), set()).add(row["active"])
    assert not [key for key, seen in states.items() if len(seen) > 1]


# --- a code pasted out of a validation report ------------------------------------------


@needs_dpm2
def test_an_occurrence_number_is_stripped_and_reported_back():
    """A validation engine numbers each application of a rule it ran: v3775_s covers 432
    cells of C_20.00 and expands once per reported record, so an outcome names
    v3775_s_62. The model has the rule, never the occurrence."""
    answer = dpm_lookup.lookup_dpm_rule("v3775_s_62")
    assert answer["found"] is True
    assert (answer["rule_code"], answer["occurrence"]) == ("v3775_s", "62")
    assert answer["tables"] == ["C_20.00"]
    assert "occurrence number 62" in answer["message"]


@needs_dpm2
def test_a_code_without_one_reports_no_occurrence():
    assert dpm_lookup.lookup_dpm_rule("v3775_s")["occurrence"] is None


@needs_dpm2
@pytest.mark.parametrize("code", ["p_1", "p_10"])
def test_a_precondition_is_a_code_and_not_a_rule(code):
    """A precondition has no severity and no module version: it gates the rules that name
    it. Answering "no such rule" would be wrong, and trimming its digits off would answer
    about a different precondition - p_10 is not p_1."""
    answer = dpm_lookup.lookup_dpm_rule(code)
    assert answer["found"] is True
    assert (answer["rule_code"], answer["occurrence"]) == (code, None)
    assert answer["type"] == "precondition"
    assert answer["scopes"] == []
    assert "gates the rules in used_by" in answer["message"]


@needs_dpm2
def test_a_precondition_names_the_rules_it_gates():
    answer = dpm_lookup.lookup_dpm_rule("p_1")
    assert answer["used_by"] == ["v22480_m"]
    assert "{v_C_97.00}" in answer["expressions"][0]


@needs_dpm2
def test_an_unknown_code_with_a_number_is_still_unknown():
    answer = dpm_lookup.lookup_dpm_rule("v9999_x_7")
    assert answer["found"] is False
    assert "check the release before the code" in answer["message"]


# --- what a hostile argument can reach --------------------------------------------------


INJECTIONS = [
    "'; DROP TABLE Operation; --",
    "' OR 1=1 --",
    "' UNION SELECT 1 --",
    'x" OR "1"="1',
    "\\'; DELETE FROM Cell; --",
]


@needs_dpm2
@pytest.mark.parametrize("evil", INJECTIONS)
@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("lookup_dpm_table", {"table": "EVIL"}),
        ("lookup_dpm_cell", {"table": "EVIL", "row": "EVIL", "column": "EVIL", "sheet": "EVIL"}),
        ("lookup_dpm_rule", {"rule_code": "EVIL"}),
        ("lookup_dpm_rules", {"table": "C_01.00", "module": "EVIL", "version": "EVIL", "dpm_release": None}),
        ("lookup_dpm_property", {"code": "EVIL"}),
        ("lookup_dpm_datapoint", {"datapoint": "EVIL"}),
        (
            "lookup_dpm_cells",
            {
                "table": "C_01.00",
                "dimension": "EVIL",
                "member": "EVIL",
                "module": None,
                "version": None,
                "dpm_release": None,
            },
        ),
        ("lookup_dpm_sums", {"table": "C_01.00", "module": "EVIL", "version": None, "dpm_release": None}),
        ("lookup_dpm_dimensions", {"table": "EVIL", "module": None, "version": None, "dpm_release": None}),
    ],
)
def test_a_hostile_argument_is_a_value_and_never_statement_text(tool, args, evil):
    """Every query is a module-level constant with `?` placeholders, run through _rows,
    so an argument reaches DuckDB as a value. The tools are also opened read_only, which
    is the second lock: the worst a leak could do is read, and these cannot do that."""
    answer = agent_tools.dispatch(tool, {key: (evil if value == "EVIL" else value) for key, value in args.items()})
    assert "error" not in answer, answer
    assert answer["found"] is False


@needs_dpm2
def test_the_database_survives_every_injection():
    """Read it after, not just during: a statement that ran would show up here."""
    with dpm_lookup._connect() as con:
        before = con.execute("SELECT count(*) FROM Operation").fetchone()
    for evil in INJECTIONS:
        agent_tools.dispatch("lookup_dpm_rule", {"rule_code": evil})
        agent_tools.dispatch("lookup_dpm_table", {"table": evil})
    with dpm_lookup._connect() as con:
        assert con.execute("SELECT count(*) FROM Operation").fetchone() == before


@needs_dpm2
def test_the_lookups_hold_a_read_only_connection():
    with dpm_lookup._connect() as con, pytest.raises(duckdb.Error):
        con.execute("CREATE TABLE scribble (a INT)")


def test_every_query_in_the_module_is_a_constant_with_placeholders():
    """The property behind the tests above: no query is built by formatting. A new one
    that interpolates an argument would pass its own test and fail this."""
    source = Path(dpm_lookup.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "execute":
            first = node.args[0] if node.args else None
            assert isinstance(first, ast.Name), f"line {node.lineno}: execute() of a built string"


# --- what happened to a datapoint, and to a coordinate ---------------------------------


def placing(release, start, table="T_01.00", row="0010", column="0010", **rest):
    """One row as the history query returns it, with the fields a classifier reads."""
    return {
        "from_release": release,
        "to_release": rest.get("to_release", ""),
        "start_release_id": start,
        "table_code": table,
        "row_code": row,
        "column_code": column,
        "sheet_code": "",
        "row_label": rest.get("row_label", "A row"),
        "column_label": rest.get("column_label", "A column"),
        "members": rest.get("members", "Assets"),
        "context": rest.get("context", "Base=Assets"),
        "metric": rest.get("metric", "Carrying amount"),
        "datapoint": 1,
        "variable_vid": start,
    }


def kinds(changes):
    return [(change["release"], change["kind"]) for change in changes]


def test_being_in_two_places_at_once_is_not_a_move():
    """A datapoint is reported by several templates in the same release - the .a/.b/.c
    variants share them - and comparing row against row instead of release against release
    turns that into a move for every release it stays put."""
    history = [
        placing("3.4", 1, table="T_01.00"),
        placing("3.4", 1, table="T_01.00.a"),
        placing("4.0", 3, table="T_01.00"),
        placing("4.0", 3, table="T_01.00.a"),
    ]
    assert kinds(dpm_lookup.changes(history)) == [("3.4", "introduced")]


def test_a_move_names_where_it_went():
    history = [placing("3.4", 1, row="0010"), placing("4.0", 3, row="0020")]
    moved = [change for change in dpm_lookup.changes(history) if change["kind"] == "moved"]
    assert len(moved) == 1
    assert "r0010" in moved[0]["was"] and "r0020" in moved[0]["now"]


def test_a_rewording_is_told_apart_from_a_move():
    """The case nobody notices: the cell and the figure are the same, the sentence shown
    to a reader is not. K_47.00.a row 0010 went from '1.' to '0.1' in DPM 4.1."""
    history = [
        placing("3.4", 1, row_label="1. Loans and advances"),
        placing("4.1", 4, row_label="0.1 Loans and advances"),
    ]
    found = dpm_lookup.changes(history)
    assert kinds(found) == [("3.4", "introduced"), ("4.1", "relabelled")]
    assert found[1]["was"].startswith("1.") and found[1]["now"].startswith("0.1")


def test_renaming_a_dimension_is_not_respecifying_the_cell():
    """Between 3.5 and 4.0 the EBA renamed dimensions wholesale - Base became Accounting
    items - while the members stayed. Calling that a changed meaning would make the
    classification useless, because it fires on almost every datapoint."""
    history = [
        placing("3.5", 2, context="Base=Assets", members="Assets"),
        placing("4.0", 3, context="Accounting items=Assets", members="Assets"),
    ]
    assert kinds(dpm_lookup.changes(history)) == [("3.5", "introduced"), ("4.0", "renamed")]


def test_different_members_are_a_respecification():
    history = [
        placing("4.0", 3, context="Performing status=Performing", members="Performing"),
        placing("4.2", 5, context="Performing status=Non-performing", members="Non-performing"),
    ]
    assert kinds(dpm_lookup.changes(history)) == [("4.0", "introduced"), ("4.2", "respecified")]


def test_one_renaming_across_many_cells_is_said_once():
    """A renaming lands on every cell of a template in the same release. Reported per cell
    it buries the one change a reader was looking for."""
    history = [
        placing("3.5", 2, row="0010", context="Base=Assets"),
        placing("3.5", 2, row="0020", context="Base=Assets"),
        placing("4.0", 3, row="0010", context="Accounting items=Assets"),
        placing("4.0", 3, row="0020", context="Accounting items=Assets"),
    ]
    assert kinds(dpm_lookup.changes(history)) == [("3.5", "introduced"), ("4.0", "renamed")]


def test_the_history_of_nothing_is_nothing():
    assert dpm_lookup.changes([]) == []


@needs_dpm2
def test_asking_for_neither_a_datapoint_nor_a_coordinate_says_which_to_ask():
    # With the database absent every tool answers that first, so this is about the
    # argument check and only reaches it when there is a database to check against.
    answer = dpm_lookup.lookup_dpm_history()
    assert answer["found"] is False
    assert "coordinate" in answer["message"]


@needs_dpm2
def test_a_coordinate_says_whether_it_has_meant_more_than_one_thing():
    """The question behind a time series keyed on a column name. This coordinate has
    carried different datapoints, and the row label says they are not the same quantity."""
    answer = dpm_lookup.lookup_dpm_history(table="K_60.00.a", row="0270", column="0010")
    assert answer["found"] is True
    assert answer["reused"] is True, "this coordinate has carried more than one datapoint"
    assert len({entry["datapoint"] for entry in answer["datapoints"]}) == len(answer["datapoints"])
    assert sum(1 for entry in answer["datapoints"] if entry["current"]) == 1
    assert "not a stable key" in answer["message"]


@needs_dpm2
def test_a_datapoint_carries_its_own_history():
    answer = dpm_lookup.lookup_dpm_history("dp471887")
    assert answer["found"] is True
    assert answer["placings"], "a datapoint that exists was reported somewhere"
    assert answer["changes"][0]["kind"] == "introduced"


@needs_dpm2
def test_an_unknown_coordinate_says_what_to_check():
    answer = dpm_lookup.lookup_dpm_history(table="F_18.00.a", row="9999", column="9999")
    assert answer["found"] is False
    assert "open table" in answer["message"]


@needs_dpm2
def test_a_datapoint_id_that_is_not_one_is_named_as_such():
    answer = dpm_lookup.lookup_dpm_history("not an id")
    assert answer["found"] is False
    assert "datapoint id" in answer["message"]


# --- a rule code, across the releases it meant different things in ----------------------


def version(release, start, expression="a = b", severities=("error",), active=True, to=""):
    """One version of a rule as the query returns it."""
    return {
        "from_release": release,
        "to_release": to,
        "start_release_id": start,
        "expression": expression,
        "description": None,
        "severities": list(severities),
        "active_anywhere": active,
    }


def rule_kinds(changes):
    return [(change["release"], change["kind"]) for change in changes]


def test_a_rule_that_never_changed_says_only_that_it_was_introduced():
    assert rule_kinds(dpm_lookup.rule_changes([version("3.4", 1)])) == [("3.4", "introduced")]


def test_a_changed_expression_is_a_rewrite():
    found = dpm_lookup.rule_changes([version("3.4", 1, "a = b"), version("4.0", 3, "a = b + c")])
    assert rule_kinds(found) == [("3.4", "introduced"), ("4.0", "rewritten")]
    assert found[1]["was"] == "a = b" and found[1]["now"] == "a = b + c"


def test_whitespace_alone_is_a_reformatting_and_said_to_be_one():
    """32 of the 2037 pairs that differ differ only in whitespace. Reported as a rewrite
    they are false alarms on a page about what changed; dropped, they are invisible to
    anyone comparing two releases byte for byte."""
    found = dpm_lookup.rule_changes([version("3.4", 1, "with {tC_05.02"), version("4.0", 3, "with{tC_05.02")])
    assert rule_kinds(found) == [("3.4", "introduced"), ("4.0", "reformatted")]


def test_a_severity_change_is_its_own_kind():
    """v0174_m is an error to DPM 4.1 and a warning from 4.2, with the same expression.
    A reader told only that the rule is unchanged would draw the wrong conclusion."""
    found = dpm_lookup.rule_changes([version("3.4", 1), version("4.2", 5, severities=("warning",))])
    assert rule_kinds(found) == [("3.4", "introduced"), ("4.2", "severity")]
    assert found[1]["was"] == "error" and found[1]["now"] == "warning"


def test_switching_a_rule_off_and_on_again_are_different_kinds():
    off = dpm_lookup.rule_changes([version("3.4", 1), version("4.0", 3, active=False)])
    on = dpm_lookup.rule_changes([version("3.4", 1, active=False), version("4.0", 3)])
    assert rule_kinds(off)[-1] == ("4.0", "deactivated")
    assert rule_kinds(on)[-1] == ("4.0", "reactivated")


def test_a_withdrawn_rule_says_when():
    found = dpm_lookup.rule_changes([version("3.4", 1, to="4.2")])
    assert rule_kinds(found)[-1] == ("4.2", "withdrawn")


def test_a_rule_url_carries_the_release_when_there_is_one():
    """A code without a release is not a statement, so the link made for a version has
    that version's release in it."""
    plain = dpm_lookup.rule_url("v0174_m")
    pinned = dpm_lookup.rule_url("v0174_m", "4.3")
    assert "rule_code=v0174_m" in plain and "release" not in plain
    assert "release=4.3" in pinned and pinned.startswith("https://")


@needs_dpm2
def test_a_rule_answer_carries_its_link_and_its_versions():
    answer = dpm_lookup.lookup_dpm_rule("v0174_m")
    assert answer["found"] is True
    assert answer["url"].endswith("rule_code=v0174_m")
    assert answer["versions"], "a rule that exists has at least one version"
    assert all(version["url"] for version in answer["versions"])
    assert answer["changes"][0]["kind"] == "introduced"


def test_two_entries_saying_the_same_thing_are_merged_for_reading():
    """fold_rules keeps them apart because their expressions differ, and validation_rules
    still does. But three bullets saying the same sentence three times is not three facts,
    and the expression that differs is the one thing a description never shows."""
    rules = [
        {"rule_code": "v09198_s", "severity": "warning", "active": True, "modules": ["PSD_FRP 1.0.1"]},
        {
            "rule_code": "v09198_s",
            "severity": "warning",
            "active": True,
            "modules": ["PSD_FRP 1.1.0", "PSD_FRP 1.2.0"],
        },
    ]
    assert dpm_lookup.rules_markdown(rules).splitlines() == [
        "- **v09198_s** - warning, in PSD_FRP 1.0.1, PSD_FRP 1.1.0, PSD_FRP 1.2.0",
    ]


def test_a_severity_that_changes_between_versions_stays_two_bullets():
    """v09247_s is a warning in PSD_FRP 1.1.0 and an error in 1.2.0. Merging those would
    tell a reader the check is one thing where the model says it is two."""
    rules = [
        {"rule_code": "v09247_s", "severity": "warning", "active": True, "modules": ["PSD_FRP 1.1.0"]},
        {"rule_code": "v09247_s", "severity": "error", "active": True, "modules": ["PSD_FRP 1.2.0"]},
    ]
    assert len(dpm_lookup.rules_markdown(rules).splitlines()) == 2


def test_the_rule_sentence_rides_under_its_bullet_with_the_plus_spelled_out():
    """The viewer renders a literal + as &#43;, which is why the build guard refuses one,
    and a hierarchy rule's sentence is full of them."""
    rules = [
        {
            "rule_code": "v09195_h",
            "severity": "warning",
            "active": True,
            "modules": ["PSD_FRP 1.2.0"],
            "description": "[A] must be equal to +[B] +[C]",
        }
    ]
    said = dpm_lookup.rules_markdown(rules)
    assert "+" not in said
    assert said.endswith("<br>[A] must be equal to plus [B] plus [C]")


def test_a_deactivated_rule_says_so_before_its_severity():
    """Dropping it would hide that the EBA ever published the check; listing it like the
    others would tell a reader to satisfy one that no validator runs."""
    off = [{"rule_code": "v1234_m", "severity": "error", "active": False, "modules": ["PSD_FRP 1.2.0"]}]
    assert dpm_lookup.rules_markdown(off) == "- **v1234_m** - deactivated by the EBA, error, in PSD_FRP 1.2.0"


def test_the_bullet_list_leaves_the_expression_out():
    """A plus sign renders as a literal `&#43;` in the OpenMetadata viewer, which is why the
    pack's build guard refuses one. The expression travels in validation_rules instead."""
    rules = [
        {
            "rule_code": "v09129_m",
            "severity": "warning",
            "active": True,
            "modules": ["PSD_FRP 1.2.0"],
            "expression": "{Y_01.01, r0010, c0010} = {Y_01.01, r0020, c0010} + {Y_01.01, r0030, c0010}",
        }
    ]
    rendered = dpm_lookup.rules_markdown(rules)
    assert "+" not in rendered
    assert rendered == "- **v09129_m** - warning, in PSD_FRP 1.2.0"


def test_no_rules_is_an_empty_bullet_list():
    assert dpm_lookup.rules_markdown([]) == ""


def test_the_swedish_labels_are_read_by_template_however_the_code_is_spelled():
    """`Y_01.01` and `Y_0101` are the same template to the rest of the module, so they are
    here too."""
    dotted = dpm_lookup.swedish_rows("Y_01.01")
    assert dotted["0010"] == "Betalningstransaktioner"
    assert dpm_lookup.swedish_rows("Y_0101") == dotted


def test_an_untranslated_template_is_an_empty_mapping_and_not_an_error():
    """Only template A is read so far. A missing Swedish label costs a reader a line;
    refusing the cell over it would cost them the answer."""
    assert dpm_lookup.swedish_rows("Y_08.01") == {}


def test_a_rule_that_carries_sheets_names_the_variants_it_reaches():
    """A warehouse column is six datapoints in a `.01` PAY template and a rule need not
    reach all six, so a bullet that did not say which would claim more than the model."""
    rules = [
        {
            "rule_code": "v09198_s",
            "severity": "warning",
            "active": True,
            "modules": ["PSD_FRP 1.2.0"],
            "sheets": ["0010", "0020"],
        }
    ]
    assert dpm_lookup.rules_markdown(rules) == ("- **v09198_s** - warning, in PSD_FRP 1.2.0, variants 0010, 0020")


def test_a_rule_without_sheets_says_nothing_about_variants():
    """lookup_dpm_cell answers for one sheet, so for its rules there is nothing to say."""
    rules = [{"rule_code": "v1_m", "severity": "error", "active": True, "modules": ["PSD_FRP 1.2.0"]}]
    assert "variants" not in dpm_lookup.rules_markdown(rules)


def test_the_annex_notes_come_back_by_row_code():
    """Only rows where the annex and the DPM do not line up carry one."""
    notes = dpm_lookup.swedish_notes("Y_01.01")
    assert "the DPM names the instrument" in notes["0010"]
    assert "0040" not in notes
    assert dpm_lookup.swedish_notes("Y_08.01") == {}


@needs_dpm2
def test_a_borrowed_connection_and_a_memo_give_the_same_answer():
    """The walk's shortcut must be a shortcut and not a different answer."""
    plain = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020")
    store = dpm_lookup.open_store()
    memo: dict = {}
    try:
        first = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020", con=store, memo=memo)
        # The second goes through the memo rather than the queries it filled.
        again = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020", con=store, memo=memo)
    finally:
        store.close()
    assert first == plain
    assert again == plain
    assert ("Y_01.01", None) in memo


@needs_dpm2
def test_a_memo_is_per_table_and_release():
    """Two templates in one walk must not read each other's headers, and the answers have
    to equal what an unmemoised lookup gives - the table code alone would still pass if the
    headers came from the wrong template."""
    plain_one = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020")
    plain_two = dpm_lookup.lookup_dpm_cell("Y_01.02", "0010", "0010")
    memo: dict = {}
    with dpm_lookup.open_store() as store:
        one = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020", con=store, memo=memo)
        two = dpm_lookup.lookup_dpm_cell("Y_01.02", "0010", "0010", con=store, memo=memo)
    assert one == plain_one
    assert two == plain_two
    assert len(memo) == 2


@needs_dpm2
def test_the_release_half_of_the_memo_key_is_load_bearing():
    """One template under two releases through one memo. Keyed on the table alone, the
    second would be handed the first release's version and headers."""
    older, newest = "4.0", "4.2"
    plain_older = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020", dpm_release=older)
    plain_newest = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020", dpm_release=newest)
    memo: dict = {}
    with dpm_lookup.open_store() as store:
        got_older = dpm_lookup.lookup_dpm_cell(
            "Y_01.01", "0190", "0020", sheet="0020", dpm_release=older, con=store, memo=memo
        )
        got_newest = dpm_lookup.lookup_dpm_cell(
            "Y_01.01", "0190", "0020", sheet="0020", dpm_release=newest, con=store, memo=memo
        )
    assert got_older == plain_older
    assert got_newest == plain_newest
    assert ("Y_01.01", older) in memo and ("Y_01.01", newest) in memo


@needs_dpm2
def test_a_miss_fills_the_memo_too():
    """Writing it only after a hit meant a walk whose cells miss paid the headers query
    every time - the one the memo exists to stop paying."""
    memo: dict = {}
    with dpm_lookup.open_store() as store:
        gone = dpm_lookup.lookup_dpm_cell("Y_01.01", "9999", "0020", sheet="0020", con=store, memo=memo)
    assert gone["found"] is False
    assert ("Y_01.01", None) in memo
