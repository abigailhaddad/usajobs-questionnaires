"""The reload of pages saved without choice letters: what gets asked for, and that old rows are replaced, not added."""
import sys
from pathlib import Path

import pyarrow as pa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apply_repair  # noqa: E402
import reload  # noqa: E402
from repair_choices import known_blocks, reletter, reload_order  # noqa: E402


def test_list_runs_to_the_blank_line():
    good = known_blocks([("Which?", ["One", "Two"])])
    text, found, unknown = reletter("1.\nWhich?\nOne\nTwo\nThree\n\n\nNote", good)
    assert (found, unknown) == (1, 0) and "C. Three" in text and "\nNote" in text


def test_teaching_pages_come_first_and_none_is_dropped():
    order = reload_order({"a": {("x",)}, "b": {("y",), ("z",)}, "c": {("y",)}, "d": set()})
    assert order[0] == "b" and sorted(order) == ["a", "b", "c", "d"]


def test_gone_and_twice_failed_pages_are_skipped():
    ts = "2027-01-02T00:00:00"
    latest = {("usastaffing", "1"): {"outcome": "not_found", "ts": ts}, ("usastaffing", "2"): {"outcome": "error", "ts": ts},
              ("usastaffing", "3"): {"outcome": "ok", "ts": "2026-11-10T00:00:00"}}
    assert reload.pick(["1", "2", "3", "4"], latest, {("usastaffing", "2"): 2}, 5) == ["3", "4"]


def test_reloaded_page_replaces_its_rows_and_keeps_announcement_facts():
    tables = {"questionnaires": pa.Table.from_pylist([{"questionnaire_id": "1", "portal": "usastaffing", "parse_status": "ok",
                                                       "hiring_agency": "H", "n_questions": 1}]),
              "questions": pa.Table.from_pylist([{"questionnaire_id": "1", "question_id": "1-001", "question_text": "old"}]),
              "sections": pa.Table.from_pylist([{"questionnaire_id": "1", "section": "s"}])}
    batch = {"questionnaires": {"1": [{"questionnaire_id": "1", "portal": "usastaffing", "parse_status": "ok", "hiring_agency": None, "n_questions": 1}]},
             "questions": {"1": [{"questionnaire_id": "1", "question_id": "1-001", "question_text": "new"}]},
             "sections": {"1": [{"questionnaire_id": "1", "section": "s"}]}}
    out, ids = apply_repair.swap_in(tables, batch)
    assert ids == {"1"} and out["questions"].to_pylist()[0]["question_text"] == "new"
    assert out["questions"].num_rows == 1 and out["questionnaires"].to_pylist()[0]["hiring_agency"] == "H"


def test_known_free_text_is_not_listed_for_reload():
    good = known_blocks([("Describe it.\nBe specific.", []), ("Which?", ["One", "Two"])])
    assert reletter("1.\nDescribe it.\nBe specific.\n", good)[1:] == (0, 0)
    assert reletter("1.\nDescribe it.\nBe specific.\nRed\nBlue\nGreen\n", good)[1:] == (0, 1)
