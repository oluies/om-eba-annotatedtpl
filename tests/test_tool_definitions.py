"""The tool definitions against the dispatch that runs them.

A tool lives in three places and agent_tools' own docstring says so: the `ToolName`
member, the `TOOLS` definition and the `case` arm. test_every_registered_tool_is_dispatchable
pins the names. These pin the *shape*, which is the half that fails silently.

Seventeen of the eighteen definitions set `strict: true`. OpenAI strict mode requires every
property a tool offers to be in `required`, so under it a model always sends every
argument - null where the caller has nothing to say - and a dispatch arm can subscript
them. The eighteenth, `explain_bim_measure`, offers four properties and requires two, so
it cannot be strict, and its arm correctly reads the other two with `.get()`.

That pairing is right today and nothing held it. Adding `strict: true` to a definition
with optional properties makes the server reject it; dropping `strict` from one of the
seventeen leaves an arm subscripting a key the model may now omit, which is a KeyError on a
turn the model cannot recover from. Both are one-line edits that look harmless.
"""

import ast

import pytest

import agent_tools
from conftest import REPO, needs_dpm2

SOURCE = REPO / "agent_tools.py"

# The registered set is not fixed: agent_tools offers the DPM lookups and explain_bim_measure
# only when the store is there, so without it `definitions()` is a shorter list and the
# seventeen this file reasons about are not all present. The premise needs the store, so the
# file does - a fresh clone should report what it could check rather than fail on a file the
# repository never promised.
pytestmark = needs_dpm2

# The one definition that is deliberately not strict. Written out so a second one cannot
# arrive unnoticed: every other tool is strict, and that is what lets its arm subscript.
NOT_STRICT = {"explain_bim_measure"}


def definitions() -> dict[str, dict]:
    """Tool name to its `function` object. Narrowed step by step because the definitions
    are literal dicts and a checker has one wide union for their values."""
    out = {}
    for tool in agent_tools.TOOLS:
        if isinstance(function := tool.get("function"), dict):
            out[str(function["name"])] = function
    return out


def schema_of(function: dict) -> tuple[set[str], set[str], object]:
    parameters = function.get("parameters")
    assert isinstance(parameters, dict), f"{function.get('name')} has no parameter schema"
    properties = parameters.get("properties")
    assert isinstance(properties, dict)
    required = parameters.get("required") or []
    return set(properties), {str(r) for r in required}, parameters.get("additionalProperties")


def args_read_by_dispatch() -> dict[str, tuple[set[str], set[str]]]:
    """Per tool: the argument names its `case` arm subscripts, and those it reads with
    `.get()`. Read from the source with ast rather than by calling, because the point is
    what the code would do with an argument the model omitted."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    by_member = {member.name: member.value for member in agent_tools.ToolName}
    found: dict[str, tuple[set[str], set[str]]] = {}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Match):
            continue
        for case in node.cases:
            members = [
                pattern.value.attr
                for pattern in (case.pattern.patterns if isinstance(case.pattern, ast.MatchOr) else [case.pattern])
                if isinstance(pattern, ast.MatchValue)
                and isinstance(pattern.value, ast.Attribute)
                and isinstance(pattern.value.value, ast.Name)
                and pattern.value.value.id == "ToolName"
            ]
            if not members:
                continue
            subscripted: set[str] = set()
            fetched: set[str] = set()
            for inner in ast.walk(ast.Module(body=case.body, type_ignores=[])):
                if (
                    isinstance(inner, ast.Subscript)
                    and isinstance(inner.value, ast.Name)
                    and inner.value.id == "args"
                    and isinstance(inner.slice, ast.Constant)
                    and isinstance(inner.slice.value, str)
                ):
                    subscripted.add(inner.slice.value)
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "get"
                    and isinstance(inner.func.value, ast.Name)
                    and inner.func.value.id == "args"
                    and inner.args
                    and isinstance(inner.args[0], ast.Constant)
                ):
                    fetched.add(str(inner.args[0].value))
            for member in members:
                if member in by_member:
                    found[by_member[member]] = (subscripted, fetched)
    return found


def test_the_set_of_non_strict_tools_is_the_one_we_know_about():
    loose = {name for name, f in definitions().items() if f.get("strict") is not True}
    assert loose == NOT_STRICT


@pytest.mark.parametrize("name", sorted(set(definitions()) - NOT_STRICT))
def test_a_strict_tool_requires_every_property_it_offers(name):
    """Strict mode's own rule. A strict definition with an optional property is rejected
    by the server, not by us, and the rejection names the schema rather than the tool."""
    properties, required, additional = schema_of(definitions()[name])
    assert properties == required, f"{name}: strict but {sorted(properties - required)} not required"
    assert additional is False, f"{name}: strict needs additionalProperties false"


@pytest.mark.parametrize("name", sorted(NOT_STRICT))
def test_a_non_strict_tool_has_something_that_makes_it_so(name):
    """If it required everything it offers it could be strict, and should be - the
    exception exists for a schema that cannot be."""
    properties, required, _ = schema_of(definitions()[name])
    assert properties - required, f"{name}: requires all it offers, so make it strict"


def test_no_arm_subscripts_an_argument_the_model_may_omit():
    """The guard that matters. Under strict mode every argument arrives, so subscripting
    is safe; without it an absent key is a KeyError. This holds the two together."""
    reads = args_read_by_dispatch()
    assert reads, "no case arms were found - the ast walk has stopped seeing the match"
    offenders = []
    for name, function in definitions().items():
        if name not in reads:
            continue
        subscripted, _ = reads[name]
        _, required, _ = schema_of(function)
        if function.get("strict") is not True and (unsafe := subscripted - required):
            offenders.append(f"{name} subscripts {sorted(unsafe)} but does not require them")
    assert not offenders, offenders


def test_every_tool_with_an_arm_is_accounted_for():
    """So the ast walk cannot quietly stop matching and leave the test above vacuous."""
    assert set(args_read_by_dispatch()) >= set(definitions())
