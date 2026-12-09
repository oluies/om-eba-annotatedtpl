"""Where a row sits in the layout, as a label.

The EBA nests its rows: `Trusted beneficiary (Art.13 RTS)` means nothing on its own, and
what it means is the path down to it - credit transfers, initiated electronically, via a
remote channel, authenticated without SCA, broken down by reason. That path is what a
reader needs and what the row label alone does not carry.

**It is a label and not a derivation.** A level can contribute two dimension members, one,
or none, and a deeper level can supersede a shallower one on the same axis: in Y_04.01,
`0200 Issuance of a payment order by a fraudster` and `0210 Lost or stolen card` are parent
and child in the layout but both Event Type, so only the leaf survives. Across the PAY
templates 90 of 216 rows have a member count that differs from their non-abstract ancestor
count, by anything from -1 to +2. Rows 0200-0270 of Y_04.01 sit under a heading that
narrows to a remote payment channel and carry no channel member at all, in the EBA's own
model - tests/test_extraction_matches_the_dpm.py holds that down.

So: render this, and read the dimensions from `row_dimensions`. Never the other way round.

Pure. The input is the headers of one table version as HEADERS_SQL returns them.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

ROWS = "Y"  # the model's direction code for rows; X is columns and Z is sheets

# Two non-breaking spaces per level. Every markdown renderer worth naming trims the
# leading ASCII whitespace in a table cell, so a plain-space indent would collapse and
# take the hierarchy with it - hence the entity, which GitHub and OpenMetadata's
# description editor both render as the space it looks like.
INDENT = "&nbsp;&nbsp;"

# `Of which Initiated electronically`, `Of which broken down by reason` and, outside PAY,
# `Of which: credit institutions` all occur, so the prefix is matched without regard to case
# and with or without its colon. The remainder is left exactly as the layout spells it.
#
# The lookahead is what keeps `Of whichever` whole: without it a pattern loose enough to
# take `Of which:` with no space would also take the first two words of that and leave
# `ever`. This module serves every framework in the model, not only PAY.
OF_WHICH = re.compile(r"^of which(?=[\s:])\s*:?\s*", re.IGNORECASE)

# A label that ends in a colon is a heading introducing the list of rows beneath it -
# `Of which fraudulent credit transfers by fraud types:`. In the Excel layout the colon
# points down at that list. In a table row it points at nothing and reads as a sentence cut
# short, so it comes off with the prefix. Punctuation only: not a word is changed.
TRAILING_COLON = re.compile(r"\s*:\s*$")

# What stands in the Code column for a level that is not reportable. Three attributes in
# the model agree on which those are - IsAbstract is set, there is no ContextID, and no
# cell carries the row - and none of them is visible in a table that prints the code the
# same way for every row. A code invites you to address it; an em dash does not.
ABSTRACT_CODE = "—"


@dataclass(frozen=True)
class Step:
    code: str
    label: str
    abstract: bool


class ChainError(Exception):
    """A parent that is not there, or a cycle. Both mean the headers are not a tree."""


def _by_code(headers: Iterable[Mapping[str, object]], direction: str) -> dict[str, Mapping[str, object]]:
    return {str(h["code"]): h for h in headers if h.get("direction") == direction}


def ancestry(headers: Iterable[Mapping[str, object]], code: str, direction: str = ROWS) -> tuple[Step, ...]:
    """Root first, the row itself last.

    Raises rather than returning a short chain: a missing parent or a cycle means the
    headers are not the tree this assumes, and a breadcrumb built from half of one reads
    like a complete answer. Measured over releases 4.2.1, 4.3 and 4.4 there are none -
    roughly 20000 headers each, every walk terminating at a root.
    """
    index = _by_code(headers, direction)
    steps: list[Step] = []
    seen: set[str] = set()
    at: str | None = code
    while at is not None:
        if at in seen:
            raise ChainError(f"{code} is in a cycle, at {at}")
        seen.add(at)
        header = index.get(at)
        if header is None:
            raise ChainError(f"{code} has no header {at} to climb to")
        steps.append(Step(code=at, label=str(header["label"]), abstract=bool(header["is_abstract"])))
        parent = header.get("parent_code")
        at = None if parent is None else str(parent)
    return tuple(reversed(steps))


def breadcrumb(steps: Sequence[Step], column_label: str | None = None) -> str:
    """The path as one line, with the column read after the root.

    The column goes second because that is how the coordinate reads: what is counted, then
    of what, then the narrowing. It is a reading order and not a hierarchy - the column is
    a different axis from the rows, and nothing here should be taken to say otherwise.

    Labels are kept exactly as the layout spells them, capitals and all. `Of which
    Initiated electronically` has that capital I in the source, and correcting it here
    would break a search against the framework's own wording.
    """
    if not steps:
        return ""
    labels = [steps[0].label, *([column_label] if column_label else []), *(s.label for s in steps[1:])]
    return ", ".join(labels)


def _cell(text: str) -> str:
    """One label, safe inside a table cell. A pipe would end the cell early."""
    return text.replace("|", "\\|")


def table(
    steps: Sequence[Step],
    column_label: str | None = None,
    sv: Mapping[str, str] | None = None,
    notes: Mapping[str, str] | None = None,
    heading: tuple[str, str] = ("Code", "Row"),
) -> str:
    """The same path as a markdown table: one row per level, the codes in order.

    What `breadcrumb` says on one line this says in two dimensions. The codes are the
    hierarchy, read top to bottom, and the label is indented to the depth it sits at. The
    `Of which` prefix comes off because the indent now carries what it was there to say;
    what follows it keeps the layout's own casing, so `Initiated electronically` keeps its
    capital I and `broken down by reason` its lower-case b.

    **Not for searching.** `breadcrumb` is the line that matches the framework's own
    wording; a stripped prefix and an entity-indented label will not. Render this for a
    reader, search with the other one.

    An abstract level has an em dash where its code would go, rather than the code and a
    word of warning after the label. In a line of prose nothing invites you to report a
    level; in a table every row looks like one you could put a number in, and the Code
    column is where that invitation is read first, so that is where it is withdrawn. The
    code itself stays in `row_chain` for anything that needs it.

    The column is a caption rather than a row. It is a different axis from the rows, and a
    row at the top of the table would read as the top of the hierarchy - which the module
    docstring spends a paragraph saying it is not.

    `sv` is the guidelines' own Swedish row labels by row code, as `gl_labels.csv` carries
    them, and it goes under the English in the same cell at the same indent. A code it does
    not cover renders the English alone: the Swedish there is the EBA's published wording,
    and a wrong Swedish label on a regulatory datapoint is worse than none. Expect gaps -
    the annex does not number the abstract heading rows, so those levels have none, and
    only template A is read so far.

    Nothing is stripped from the Swedish. The annex phrases a child row as `Som initierats
    elektroniskt`, with no `Varav` to drop, and supplying one would be writing regulatory
    text rather than quoting it.

    `notes` says where the annex's Swedish and the DPM's English do not line up, and rides
    with the Swedish line it qualifies. Without it a broader label reads as a plain
    translation of the English above it, which is the one thing this path exists to avoid.
    A note for a level with no Swedish is not shown: there is nothing for it to qualify.

    `heading` names the two columns. The Swedish table says `Kod` and `Rad` in its own
    header rather than being introduced by one, which is a line that does not repeat what
    the table already says.

    Pure. An empty chain is an empty string, as with `breadcrumb`.
    """
    if not steps:
        return ""
    lines = [f"Column: {_cell(column_label)}", ""] if column_label else []
    lines += [f"| {heading[0]} | {heading[1]} |", "| --- | --- |"]
    for depth, step in enumerate(steps):
        indent = INDENT * depth
        label = f"{indent}{_cell(TRAILING_COLON.sub('', OF_WHICH.sub('', step.label)))}"
        swedish = (sv or {}).get(step.code, "").strip()
        if swedish:
            note = (notes or {}).get(step.code, "").strip()
            said = TRAILING_COLON.sub("", swedish) + (f" ({note})" if note else "")
            label += f"<br>{indent}*{_cell(said)}*"
        lines.append(f"| {ABSTRACT_CODE if step.abstract else step.code} | {label} |")
    return "\n".join(lines)
