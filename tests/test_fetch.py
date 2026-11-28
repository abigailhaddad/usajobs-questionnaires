import json
from pathlib import Path

from usajq import fetch
from usajq.ids import portal_and_id


def test_portal_and_id():
    assert portal_and_id("https://apply.usastaffing.gov/ViewQuestionnaire/12445428") == ("usastaffing", "12445428")
    assert portal_and_id("https://jobs.monstergovt.com/gsa/vacancy/previewVacancyQuestions.hms?orgId=1&jnum=112336") == ("monster", "112336")
    assert portal_and_id("https://jobs.monstergovt.com/x/ros/rosDashboard.hms?O=5&J=77") == ("monster", "77")
    assert portal_and_id("https://example.com/") == ("other", None)


def test_monster_preview_url():
    u = "https://jobs.monstergovt.com/gsa/nga/ros/rosDashboard.hms?O=12&J=345"
    assert fetch.monster_preview_url(u) == "https://jobs.monstergovt.com/gsa/vacancy/previewVacancyQuestions.hms?orgId=12&jnum=345"
    assert fetch.monster_preview_url("https://jobs.monstergovt.com/gsa/rospost/?O=1&J=2").endswith("orgId=1&jnum=2")
    assert fetch.monster_preview_url("https://example.com/") is None
    assert fetch.monster_preview_url("https://jobs.monstergovt.com/gsa/") is None


GOOD = "Position Title\nX\nAgency\nY\nAnnouncement Number\nZ\n" + "a" * 600


def test_classify_ok_and_not_found():
    assert fetch.classify_text(200, GOOD) == ("ok", "")
    assert fetch.classify_text(404, "gone")[0] == "not_found"
    assert fetch.classify_text(200, "This questionnaire is no longer available")[0] == "not_found"
    assert fetch.classify_text(200, "<shell only>")[0] == "error"


def test_any_refusal_is_blocked():
    assert fetch.classify_text(403, "")[0] == "blocked"
    assert fetch.classify_text(429, "")[0] == "blocked"
    assert fetch.classify_text(200, "Please complete the CAPTCHA to continue")[0] == "blocked"
    assert fetch.classify_text(200, "Access Denied")[0] == "blocked"
    assert fetch.classify_text(200, "Too many requests, slow down")[0] == "blocked"
    assert fetch.classify_text(500, "")[0] == "error"


def test_state_remembers_and_resumes(tmp_path):
    p = tmp_path / "attempts.jsonl"
    s = fetch.State(p)
    assert not s.done("usastaffing", "1")
    s.add("usastaffing", "1", "ok")
    s.add("usastaffing", "2", "not_found")
    s.add("usastaffing", "3", "error")
    s.add("usastaffing", "4", "blocked")
    s2 = fetch.State(p)  # a new process reads the same file
    assert s2.done("usastaffing", "1") and s2.done("usastaffing", "2")
    assert not s2.done("usastaffing", "3")  # one error: try again
    s2.add("usastaffing", "3", "error")
    assert s2.done("usastaffing", "3")  # two errors: stop retrying
    assert not s2.done("usastaffing", "4")  # a block is never "done": a person decides
    assert len(p.read_text().splitlines()) == 5
    assert json.loads(p.read_text().splitlines()[0])["outcome"] == "ok"


def test_daily_budget(tmp_path, monkeypatch):
    from usajq import config

    monkeypatch.setattr(config, "MAX_REQUESTS_PER_DAY", 5)
    s = fetch.State(tmp_path / "a.jsonl")
    assert fetch.todays_budget(s) == 5
    for i in range(3):
        s.add("usastaffing", str(i), "ok")
    assert fetch.todays_budget(s) == 2
    assert fetch.todays_budget(s, limit=1) == 1
    for i in range(3, 9):
        s.add("usastaffing", str(i), "ok")
    assert fetch.todays_budget(s) == 0


def test_breaker_trips_only_when_nothing_has_worked():
    assert not fetch.breaker_tripped({"ok": 0, "not_found": 0, "error": 7, "blocked": 0}, after=8)
    assert fetch.breaker_tripped({"ok": 0, "not_found": 0, "error": 8, "blocked": 0}, after=8)
    assert not fetch.breaker_tripped({"ok": 1, "not_found": 0, "error": 20, "blocked": 0}, after=8)
    assert not fetch.breaker_tripped({"ok": 0, "not_found": 3, "error": 9, "blocked": 0}, after=8)  # a clear "not found" is a real answer


SKELETON = (
    "Position Title\nAgency\nAnnouncement Number\nOpens in new window\nOpen Period\nLoading...\n"
    " Terms of Use\n FOIA\n Privacy & Cookies\n USAJOBS.gov\n OPM\n USA.gov\n"
    "© 2026 US Office of Personnel Management\nThis is a USA Staffing® System"
)


def test_loading_skeleton_is_not_a_questionnaire():
    # The skeleton shows the field labels and "Loading...". Reading the page at that moment was the
    # bug behind the pilot's 222-character results.
    assert 200 < len(SKELETON) < 300
    outcome, why = fetch.classify_text(200, SKELETON)
    assert outcome == "error"
    assert "loading" in why


def test_app_error_page_is_an_error_not_a_block():
    text = " Help Center\n Login\nUSA Staffing has encountered an Error.\n\nPlease Return To USAJOBS and try your application again."
    outcome, why = fetch.classify_text(200, text)
    assert outcome == "error" and why == "app error page"


def test_rendered_wait_ignores_the_skeleton():
    # The wait condition must not be satisfied by the field labels alone.
    assert "Loading..." in fetch.RENDERED_JS and "length>600" in fetch.RENDERED_JS
    # "Position Title" may appear only as part of the header-values pattern, never alone as the signal
    assert fetch.RENDERED_JS.count("Position Title") == 1 and "(?!Agency" in fetch.RENDERED_JS


def test_rendered_questionnaire_is_ok():
    body = "Position Title\nCook\nAgency\nVeterans Health Administration\nAnnouncement Number\nCBTD-1\n" + "Question text. " * 80
    assert fetch.classify_text(200, body) == ("ok", "")


def test_default_scope_is_2025_onward(tmp_path):
    import importlib.util
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location("backfill", Path(__file__).resolve().parents[1] / "scripts" / "backfill.py")
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)
    args = SimpleNamespace(have=None, portal="usastaffing", years=None, per_year=None)
    rows = bf.pick(args, fetch.State(tmp_path / "s.jsonl"))
    assert rows and min(r[0] for r in rows) >= "2025"
    older = bf.pick(SimpleNamespace(have=None, portal="usastaffing", years=["2019"], per_year=None), fetch.State(tmp_path / "s2.jsonl"))
    assert older and all(r[0] == "2019" for r in older)


def test_rendered_wait_needs_header_values():
    # The header values can arrive a moment after the questions. 10 of 300 pages in the first batch were
    # read in that gap, with the labels but no title, agency or announcement number.
    assert "Position Title" in fetch.RENDERED_JS  # only inside the header-values pattern
    assert "(?!Agency" in fetch.RENDERED_JS


def test_ok_counts_as_done_only_once_published(tmp_path):
    # A fetch whose publish failed or never ran (the 300-id local batch of 2026-11-06) must be asked for again.
    s = fetch.State(tmp_path / "a.jsonl")
    s.add("usastaffing", "1", "ok")
    s.add("usastaffing", "2", "ok")
    s.add("usastaffing", "3", "not_found")
    s.add("usastaffing", "4", "error")
    s.add("usastaffing", "4", "error")
    s.add("usastaffing", "5", "blocked")
    pub = {("usastaffing", "1")}
    assert s.done("usastaffing", "1", published=pub)
    assert not s.done("usastaffing", "2", published=pub)  # ok but not on Hugging Face
    assert s.done("usastaffing", "3", published=pub)  # not_found, error and blocked are unchanged
    assert s.done("usastaffing", "4", published=pub)
    assert not s.done("usastaffing", "5", published=pub)
    assert s.done("usastaffing", "2")  # without the published set, ok alone is enough (local runs)
    assert s.ok_unpublished("usastaffing", "2", pub) and not s.ok_unpublished("usastaffing", "1", pub)
    assert not s.ok_unpublished("usastaffing", "3", pub)


def _backfill_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("backfill", Path(__file__).resolve().parents[1] / "scripts" / "backfill.py")
    bf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf)
    return bf


def test_pick_refetches_ok_but_unpublished_first(tmp_path, monkeypatch):
    import pandas as pd
    from types import SimpleNamespace
    from usajq import config
    inv = pd.DataFrame({
        "questionnaire_id": ["10", "11", "12", "13", "14", "15"],
        "portal": ["usastaffing"] * 6,
        "url": [""] * 6,
        "first_seen_month": ["2026-11", "2026-10", "2025-01", "2026-11", "2026-09", "2024-05"],
    })
    (tmp_path / "data").mkdir()
    inv.to_parquet(tmp_path / "data" / "id_inventory.parquet")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    s = fetch.State(tmp_path / "s.jsonl")
    s.add("usastaffing", "10", "ok")         # ok and published: skip
    s.add("usastaffing", "12", "ok")         # ok, not published, oldest month: must come first anyway
    s.add("usastaffing", "13", "not_found")  # settled
    s.add("usastaffing", "15", "ok")         # ok, not published, but before MIN_YEAR: out of scope as before
    have = tmp_path / "have.csv"
    have.write_text("usastaffing,10\nusastaffing,14\n")
    bf = _backfill_module()
    args = SimpleNamespace(have=str(have), portal="usastaffing", years=None, per_year=None)
    ids = [r[3] for r in bf.pick(args, s)]
    assert ids == ["12", "11"]
    # without --have the old rule holds: ok in the state file is enough
    args = SimpleNamespace(have=None, portal="usastaffing", years=None, per_year=None)
    assert [r[3] for r in bf.pick(args, s)] == ["11", "14"]
    # a --have path that does not exist must stop the run, not re-fetch every ok id
    import pytest
    with pytest.raises(SystemExit):
        bf.pick(SimpleNamespace(have=str(tmp_path / "missing.csv"), portal="usastaffing", years=None, per_year=None), s)


# Real text from usastaffing 13051336 (fetched 2026-11-28). The run of 2026-11-28 stopped on it as "blocked".
DCSA_13051336 = (
    "Position Title\nCOMPUTER SCIENTIST\nAgency\nDefense Counterintelligence and Security Agency\n"
    "Announcement Number\nDCSA-26-13051336-P\nOpens in new window\nOpen Period\nSep 01, 2026 to Sep 14, 2026\n"
    "For preview purposes only. To apply, please return to the USAJOBS announcement and click the Apply button.\n"
    + "Question text. " * 40 +
    "Experience architecting and managing high-volume API connections to numerous external data providers "
    "(to include managing rate limiting, error handling, and token authentication). Experience establishing "
    "rigorous coding standards and technical debt governance."
)


def test_marker_words_inside_a_questionnaire_are_not_a_block():
    assert "rate limit" in DCSA_13051336.lower()
    assert fetch.classify_text(200, DCSA_13051336) == ("ok", "")
    # 403 and 429 are refusals whatever the page says
    assert fetch.classify_text(403, DCSA_13051336)[0] == "blocked"
    assert fetch.classify_text(429, DCSA_13051336)[0] == "blocked"


def test_a_real_block_page_is_still_blocked():
    for page in ("Access Denied. You don't have permission to access this server. " * 20,
                 "Please verify you are a human. Complete the captcha to continue.",
                 "Too many requests. Rate limit exceeded, try again later."):
        assert fetch.classify_text(200, page) == ("blocked", "block marker in page")
    # a block page that names the fields but has no questionnaire content stays blocked
    assert fetch.classify_text(200, "Position Title Agency Loading... unusual traffic from your network")[0] == "blocked"


def test_error_retries_count_errors_in_a_row(tmp_path):
    # 13122996 and three others: ok on 2026-11-28 (never published), asked for again, one "app error page".
    # Counting every attempt made that one error look like the second, so the id was never tried again.
    p = tmp_path / "a.jsonl"
    s = fetch.State(p)
    s.add("usastaffing", "1", "ok")
    s.add("usastaffing", "1", "error")
    assert not fetch.State(p).done("usastaffing", "1", published=set())  # one error after an ok: retry
    s.add("usastaffing", "1", "error")
    assert fetch.State(p).done("usastaffing", "1", published=set())  # two in a row: stop
    s.add("usastaffing", "2", "error")
    s.add("usastaffing", "2", "error")
    assert fetch.State(p).done("usastaffing", "2")  # unchanged for ids that only ever errored
