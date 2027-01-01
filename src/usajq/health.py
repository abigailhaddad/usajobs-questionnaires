"""Health check for a backfill run. Exit non-zero, loudly, when something is wrong.

A job that quietly collects nothing looks green and stays that way for weeks, so this checks
the state file and the batch it just built, and the workflow turns any problem into a red run.
"""
import json
import sys
from pathlib import Path

MIN_OK_SHARE = 0.5      # of the attempts in the recent window, how many must have been ok or not_found
WINDOW = 200            # attempts to look at
MIN_PARSED_SHARE = 0.9  # of the ok pages in a batch, how many must parse into questions
# A page can parse and still be wrong. These two look at what came out.
MAX_CHOICE_MISMATCH = 0.15  # pages where parsed choices differ from the page's buttons; 3 of 60 on 2027-01-01, ~all when broken
MAX_FREE_TEXT = 0.2         # questions with no choices; the 2025 release had about 5%, the broken batches 96%


def load_attempts(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def false_block(a):
    """A "blocked" record that was really a rendered questionnaire: HTTP 200 and the stored snippet has the
    questionnaire header. Before fetch.classify_text checked for questionnaire content first, a marker phrase
    in the question text ("rate limiting" in usastaffing 13051336) was recorded as a block."""
    sn = (a.get("snippet") or "").lower()
    return a.get("http_status") == 200 and "position title" in sn and "announcement number" in sn


def check_quality(quality):
    """quality: the batch's "quality:" counts from build_release.py. Returns a list of problems."""
    problems = []
    n, free = quality.get("questions", 0), quality.get("free_text", 0)
    if n >= 100 and free / n > MAX_FREE_TEXT:
        problems.append(f"{free} of {n} questions have no answer choices ({free / n:.0%}); the parser is probably losing them")
    pages, bad = quality.get("pages_checked", 0), quality.get("choice_mismatch", 0)
    if pages >= 20 and bad / pages > MAX_CHOICE_MISMATCH:
        problems.append(f"on {bad} of {pages} pages the parsed choices don't match the buttons and boxes on the page")
    return problems


def check(attempts, today, batch_status=None, expected_min_attempts=1):
    """Return a list of problems (empty means healthy).

    attempts: records from the state file. today: 'YYYY-MM-DD'. batch_status: parse_status counts
    for the batch just built, e.g. {"ok": 1900, "html_shell": 3}.
    """
    problems = []
    todays = [a for a in attempts if a["ts"].startswith(today)]
    if len(todays) < expected_min_attempts:
        problems.append(f"only {len(todays)} attempts today (expected at least {expected_min_attempts})")
    if any(a["outcome"] == "blocked" and not false_block(a) for a in todays):
        problems.append("the site refused a request today (outcome blocked); a person must look before the next run")
    recent = attempts[-WINDOW:]
    if len(recent) >= 20:
        good = sum(1 for a in recent if a["outcome"] in ("ok", "not_found"))
        if good / len(recent) < MIN_OK_SHARE:
            problems.append(f"only {good} of the last {len(recent)} attempts returned a questionnaire or a clear not-found")
    if todays and all(a["outcome"] == "error" for a in todays) and len(todays) >= 8:
        problems.append("every attempt today was an error: the fetch method may have stopped working")
    if batch_status:
        ok = batch_status.get("ok", 0) + batch_status.get("ok_missing_header", 0)
        pages = ok + batch_status.get("no_questions", 0) + batch_status.get("not_a_questionnaire", 0)
        if pages >= 20 and ok / pages < MIN_PARSED_SHARE:
            problems.append(f"only {ok} of {pages} pages parsed into questions: the page layout may have changed")
    return problems


def main(argv=None):
    import argparse
    from datetime import datetime, timezone

    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state/attempts.jsonl")
    ap.add_argument("--batch-stats", help="stats.json written by build_release.py for this batch")
    ap.add_argument("--min-attempts", type=int, default=1)
    args = ap.parse_args(argv)
    batch = None
    if args.batch_stats and Path(args.batch_stats).exists():
        raw = json.loads(Path(args.batch_stats).read_text())
        batch = {k.split(":", 1)[1]: v for k, v in raw.items() if k.startswith("usastaffing:")}
    today = datetime.now(timezone.utc).date().isoformat()
    problems = check(load_attempts(args.state), today, batch, args.min_attempts)
    if batch is not None:
        problems += check_quality({k.split(":", 1)[1]: v for k, v in raw.items() if k.startswith("quality:")})
    for p in problems:
        print("[health] PROBLEM:", p)
    if problems:
        return 1
    print("[health] ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
