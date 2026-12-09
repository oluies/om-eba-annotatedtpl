"""Where a row sits, and the line that says so.

The chain is the one thing in the pack that reads like a dimension derivation and is not,
so the tests say both: that it reproduces the path the layout draws, and that nothing here
claims it accounts for a row's members.
"""

import pytest

import dpm_lookup
import row_chain
from conftest import needs_dpm2
from row_chain import ChainError, ancestry, breadcrumb, table

# Headers as HEADERS_SQL returns them, trimmed to what the chain reads.
TREE = [
    {"direction": "Y", "code": "0010", "label": "Credit transfers", "parent_code": None, "is_abstract": False},
    {
        "direction": "Y",
        "code": "0040",
        "label": "Of which Initiated electronically",
        "parent_code": "0010",
        "is_abstract": False,
    },
    {
        "direction": "Y",
        "code": "0160",
        "label": "Of which broken down by reason",
        "parent_code": "0040",
        "is_abstract": True,
    },
    {
        "direction": "Y",
        "code": "0190",
        "label": "Trusted beneficiary (Art.13 RTS)",
        "parent_code": "0160",
        "is_abstract": False,
    },
    # A column with a code that collides with a row's, which is why direction is filtered.
    {"direction": "X", "code": "0010", "label": "Payment transactions", "parent_code": None, "is_abstract": False},
]

TARGET = (
    "Credit transfers, Fraudulent payment transactions, Of which Initiated electronically, "
    "Of which initiated via remote payment channel, "
    "Of which authenticated via non-strong customer authentication, "
    "Of which broken down by reason for authentication via non-strong customer authentication, "
    "Trusted beneficiary (Art.13 RTS)"
)


def test_the_chain_runs_root_first_and_the_row_last():
    assert [s.code for s in ancestry(TREE, "0190")] == ["0010", "0040", "0160", "0190"]


def test_a_row_code_is_not_a_column_code():
    """Both axes use 0010 in this template. Reading the wrong one would root the chain in a
    column, which is a different axis entirely."""
    assert [s.label for s in ancestry(TREE, "0010")] == ["Credit transfers"]
    assert [s.label for s in ancestry(TREE, "0010", direction="X")] == ["Payment transactions"]


def test_an_abstract_level_is_carried_and_marked():
    """It belongs in the label - the target wording includes it - and a consumer that wants
    only reportable levels needs to be able to tell."""
    steps = ancestry(TREE, "0190")
    assert [s.abstract for s in steps] == [False, False, True, False]


def test_a_missing_parent_raises_rather_than_shortening_the_chain():
    orphan = [{"direction": "Y", "code": "0200", "label": "x", "parent_code": "9999", "is_abstract": False}]
    with pytest.raises(ChainError, match="no header 9999"):
        ancestry(orphan, "0200")


def test_a_cycle_raises():
    loop = [
        {"direction": "Y", "code": "a", "label": "a", "parent_code": "b", "is_abstract": False},
        {"direction": "Y", "code": "b", "label": "b", "parent_code": "a", "is_abstract": False},
    ]
    with pytest.raises(ChainError, match="cycle"):
        ancestry(loop, "a")


def test_the_column_is_read_after_the_root():
    line = breadcrumb(ancestry(TREE, "0190"), "Fraudulent payment transactions")
    assert line.startswith("Credit transfers, Fraudulent payment transactions, Of which Initiated")


def test_without_a_column_the_line_is_the_rows_alone():
    assert breadcrumb(ancestry(TREE, "0190")) == (
        "Credit transfers, Of which Initiated electronically, "
        "Of which broken down by reason, Trusted beneficiary (Art.13 RTS)"
    )


def test_an_empty_chain_is_an_empty_line():
    assert breadcrumb(()) == ""


def test_labels_are_kept_as_the_layout_spells_them():
    """`Of which Initiated electronically` has that capital I in the source. Correcting it
    would break a search against the framework's own wording."""
    assert "Of which Initiated electronically" in breadcrumb(ancestry(TREE, "0190"))


def test_the_module_says_it_is_not_a_derivation():
    """The one thing a reader has to take from the docstring, so it is held in place."""
    assert row_chain.__doc__ and "not a derivation" in row_chain.__doc__


@needs_dpm2
def test_the_target_wording_for_y0101_r0190_c0020():
    """End to end against the model: the line the target asked for, verbatim.

    The target as typed lowercased `credit transfers` and `of which broken down`; the
    labels here are the layout's own casing, which is what a search has to match.
    """
    answer = dpm_lookup.lookup_dpm_cell("Y_01.01", "0190", "0020", sheet="0020")
    assert answer["found"] is True
    assert answer["breadcrumb"] == TARGET
    # The same path, rendered: the caption first, then the codes as the hierarchy.
    assert answer["breadcrumb_table"].startswith("Column: Fraudulent payment transactions\n\n| Code | Row |")
    assert "Of which" not in answer["breadcrumb_table"]
    assert "Trusted beneficiary (Art.13 RTS)" in answer["breadcrumb_table"].splitlines()[-1]
    assert "breadcrumb_table is the same path rendered for a reader" in answer["message"]
    # The guidelines' own Swedish, under the English, for the levels the annex numbers.
    # The note rides with it: the annex names this row more broadly than the DPM does,
    # and without it the Swedish reads as a plain translation of the English above.
    assert "*Betalningstransaktioner (annex 2 names this row" in answer["breadcrumb_table"]
    assert "*Betrodd mottagare (art.13 i RTS)*" in answer["breadcrumb_table"]
    abstract_row = next(line for line in answer["breadcrumb_table"].splitlines() if line.startswith("| — |"))
    assert "<br>" not in abstract_row
    assert [s["code"] for s in answer["row_chain"]] == ["0010", "0040", "0050", "0110", "0160", "0190"]
    assert [s["abstract"] for s in answer["row_chain"]] == [False, False, False, False, True, False]


def test_the_table_reads_the_codes_top_to_bottom_and_indents_the_label():
    """The codes in order are the hierarchy; the indent says how deep each one sits."""
    lines = table(ancestry(TREE, "0190")).splitlines()
    assert lines[0] == "| Code | Row |"
    assert [line.split("|")[1].strip() for line in lines[2:]] == ["0010", "0040", "—", "0190"]
    assert lines[2].endswith("| Credit transfers |")
    assert lines[3].endswith("| &nbsp;&nbsp;Initiated electronically |")
    assert lines[5].endswith("Trusted beneficiary (Art.13 RTS) |")
    assert lines[5].count("&nbsp;") == 6
    assert lines[4].startswith("| — |")  # 0160, the abstract level


def test_of_which_comes_off_and_the_rest_of_the_casing_stays():
    """The indent carries what the prefix said. What follows it is the layout's own text,
    which is why one row keeps a capital I and the other a lower-case b."""
    rendered = table(ancestry(TREE, "0190"))
    assert "Of which" not in rendered
    assert "Initiated electronically" in rendered
    assert "broken down by reason" in rendered


def test_an_abstract_level_has_a_dash_where_its_code_would_go():
    """In a line of prose nothing invites you to report a level. In a table every row looks
    like one you could put a number in, and the Code column is where that invitation is
    read first - so that is where it is withdrawn."""
    lines = table(ancestry(TREE, "0190")).splitlines()
    assert any(line.startswith("| — |") for line in lines)
    assert not any("| 0160 |" in line for line in lines)
    assert any(line.startswith("| 0190 |") for line in lines)
    assert "*(abstract)*" not in "\n".join(lines)


def test_the_code_of_an_abstract_level_is_still_in_the_chain():
    """Only the rendering withholds it. A caller that needs the code still has it."""
    assert [step.code for step in ancestry(TREE, "0190")] == ["0010", "0040", "0160", "0190"]


def test_a_heading_label_loses_its_trailing_colon():
    """`Of which fraudulent credit transfers by fraud types:` points down at the list of
    rows beneath it in the Excel layout. In a table row the colon points at nothing and
    reads as a sentence cut short. Punctuation only - not a word is changed."""
    tree = [
        {
            "direction": "Y",
            "code": "0110",
            "label": "Of which authenticated",
            "parent_code": None,
            "is_abstract": False,
        },
        {
            "direction": "Y",
            "code": "0120",
            "label": "Of which fraudulent credit transfers by fraud types:",
            "parent_code": "0110",
            "is_abstract": True,
        },
    ]
    rendered = table(ancestry(tree, "0120"))
    assert "fraudulent credit transfers by fraud types |" in rendered
    assert "types:" not in rendered


def test_the_column_is_a_caption_and_not_a_row():
    """It is a different axis. A row at the top of the table would read as the top of the
    hierarchy, which is the one thing this module says the chain is not."""
    rendered = table(ancestry(TREE, "0190"), "Fraudulent payment transactions")
    assert rendered.startswith("Column: Fraudulent payment transactions\n\n| Code |")
    assert "| Fraudulent payment transactions |" not in rendered


def test_without_a_column_there_is_no_caption():
    assert table(ancestry(TREE, "0190")).startswith("| Code |")


def test_an_empty_chain_is_an_empty_table():
    assert table(()) == ""


def test_a_pipe_in_a_label_does_not_end_the_cell():
    """No PAY label carries one, but a renderer that met one would lose the row."""
    odd = [{"direction": "Y", "code": "0010", "label": "a | b", "parent_code": None, "is_abstract": False}]
    assert table(ancestry(odd, "0010")).endswith("| 0010 | a \\| b |")


SWEDISH = {
    "0010": "Betalningstransaktioner",
    "0040": "Som initierats elektroniskt",
    "0190": "Betrodd mottagare (art.13 i RTS)",
}


def test_the_swedish_goes_under_the_english_at_the_same_indent():
    """Under, not beside: the row keeps one line per level, so the hierarchy still reads
    down the Code column."""
    row = next(line for line in table(ancestry(TREE, "0190"), sv=SWEDISH).splitlines() if "| 0040 |" in line)
    assert row == ("| 0040 | &nbsp;&nbsp;Initiated electronically<br>&nbsp;&nbsp;*Som initierats elektroniskt* |")


def test_a_level_the_annex_does_not_number_renders_the_english_alone():
    """0160 is abstract, and the annex numbers no heading rows, so there is no published
    Swedish for it. Absence is reported by absence - never by a placeholder, and never by
    translating it here."""
    row = next(line for line in table(ancestry(TREE, "0190"), sv=SWEDISH).splitlines() if line.startswith("| — |"))
    assert "<br>" not in row
    assert row.endswith("broken down by reason |")


def test_no_swedish_at_all_is_the_table_as_it_was():
    assert table(ancestry(TREE, "0190"), sv={}) == table(ancestry(TREE, "0190"))


def test_nothing_is_stripped_from_the_swedish():
    """The annex says `Som initierats elektroniskt`. There is no `Varav` to drop, and
    supplying one would be writing regulatory text rather than quoting it."""
    rendered = table(ancestry(TREE, "0190"), sv=SWEDISH)
    assert "*Som initierats elektroniskt*" in rendered
    assert "Varav" not in rendered


def test_the_prefix_comes_off_in_both_spellings():
    """`lookup_dpm_cell` serves every framework, and outside PAY the DPM writes the prefix
    with a colon: C_01.00 r0045 and F_04.01 both do."""
    tree = [
        {"direction": "Y", "code": "0040", "label": "Capital", "parent_code": None, "is_abstract": False},
        {
            "direction": "Y",
            "code": "0045",
            "label": "Of which: Capital instruments subscribed by public authorities",
            "parent_code": "0040",
            "is_abstract": False,
        },
    ]
    rendered = table(ancestry(tree, "0045"))
    assert "Capital instruments subscribed by public authorities |" in rendered
    assert "Of which" not in rendered


def test_a_word_that_merely_starts_with_of_which_is_left_whole():
    """A pattern loose enough to take `Of which:` with no space would otherwise take the
    first two words of `Of whichever` and leave `ever`."""
    tree = [{"direction": "Y", "code": "0010", "label": "Of whichever", "parent_code": None, "is_abstract": False}]
    assert "Of whichever |" in table(ancestry(tree, "0010"))


def test_a_note_rides_with_the_swedish_line_it_qualifies():
    """Without it a broader label reads as a plain translation of the English above it."""
    rendered = table(ancestry(TREE, "0190"), sv=SWEDISH, notes={"0010": "the annex is broader"})
    assert "*Betalningstransaktioner (the annex is broader)*" in rendered


def test_a_note_for_a_level_with_no_swedish_is_not_shown():
    """There is nothing for it to qualify; the English fallback already says why."""
    rendered = table(ancestry(TREE, "0190"), sv=SWEDISH, notes={"0160": "a note"})
    assert "a note" not in rendered


def test_a_swedish_heading_loses_its_colon_before_the_note():
    """The note goes after the label, so the colon has to come off first or it strands."""
    rendered = table(ancestry(TREE, "0190"), sv={"0010": "Betalningstransaktioner:"}, notes={"0010": "broader"})
    assert "*Betalningstransaktioner (broader)*" in rendered


def test_the_breadcrumb_is_left_alone_by_the_table():
    """The line that matches the framework's wording must keep matching it: the table strips
    a prefix and indents with an entity, and a search against the EBA's text needs neither."""
    steps = ancestry(TREE, "0190")
    assert breadcrumb(steps) == (
        "Credit transfers, Of which Initiated electronically, "
        "Of which broken down by reason, Trusted beneficiary (Art.13 RTS)"
    )
