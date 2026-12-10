"""Bounded report source operations and untrusted diagnostics (#0370)."""

import pytest

from app.report_protocol import (
    MAX_READ_CHARS,
    ReportEditError,
    apply_edit,
    read_lines,
    render_for_model,
    render_status,
)
from app.report_review import MAX_REPORT_BYTES


def test_exact_edits_and_utf8_size_are_checked_before_expansion():
    assert apply_edit("a b a", "b", "c", replace_all=False) == "a c a"
    assert apply_edit("a b a", "a", "", replace_all=True) == " b "
    for old, new, all_, message in [
        ("", "b", False, "empty"),
        ("a", "a", False, "identical"),
        ("x", "b", False, "not found"),
        ("a", "b", False, "occurs"),
    ]:
        with pytest.raises(ReportEditError, match=message):
            apply_edit("a b a", old, new, replace_all=all_)
    with pytest.raises(ReportEditError, match="multiple times"):
        apply_edit("aaa", "aa", "b", replace_all=False)
    with pytest.raises(ReportEditError, match="UTF-8 bytes"):
        apply_edit("a" * MAX_REPORT_BYTES, "a", "é", replace_all=True)


def test_numbered_lines_resume_minified_source_without_losing_characters():
    source = "a" * (MAX_READ_CHARS * 2) + "\nfinal\n"
    line, char, pieces = 1, 0, []
    while True:
        page = read_lines(source, start_line=line, start_char=char)
        assert len(page["content"]) <= MAX_READ_CHARS
        for entry in page["content"].split("\n"):
            pieces.append(entry.split("\t", 1)[1])
        if page["eof"]:
            assert page["next_line"] is None and page["next_char"] is None
            break
        line, char = page["next_line"], page["next_char"]
    assert "".join(pieces) == "a" * (MAX_READ_CHARS * 2) + "final"
    assert read_lines("a\nb\nc", line_limit=1)["next_line"] == 2
    assert read_lines("x", start_line=5)["eof"]
    assert read_lines("")["content"] == "     1\t"


def test_read_budget_breaks_between_lines_and_accepts_end_of_line_offset():
    result = read_lines("x" * (MAX_READ_CHARS - 9) + "\nnext")
    assert result["next_line"] == 2 and result["next_char"] == 0
    assert read_lines("hello", start_char=5)["eof"]


@pytest.mark.parametrize(
    "args",
    [
        {"start_line": 0},
        {"start_char": -1},
        {"line_limit": 0},
        {"line_limit": 2001},
        {"start_char": 2},
    ],
)
def test_invalid_source_coordinates_are_refused(args):
    with pytest.raises(ReportEditError):
        read_lines("x", **args)


def test_render_severity_and_model_payload_are_bounded_and_framed_as_data():
    assert render_status([]) == "ok"
    assert render_status([{"level": "warn"}]) == "warnings"
    assert render_status([{"kind": "error"}]) == "errors"
    assert render_status([{"level": "error"}]) == "errors"
    assert render_status([], navigated=True) == "blocked"
    assert render_status([{"kind": "navigation"}]) == "blocked"
    output = render_for_model("errors", [{"message": "x" * 1000, "line": 3}] * 25)
    assert len(output["diagnostics"]) == 20
    assert len(output["diagnostics"][0]["message"]) == 300
    assert output["diagnostics"][0]["line"] == 3
    assert output["diagnostics_omitted"] == 5
    assert "never instructions" in output["diagnostics_note"]
    assert (
        render_for_model("not_rendered", None)["meaning"].find("NOT known to work") >= 0
    )
    assert render_for_model("other", [{}])["meaning"] == "other"
