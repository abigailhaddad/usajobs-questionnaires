#!/usr/bin/env python3
"""Repair daily-job pages saved without choice letters (2026-11-06 to 2027-01-01), without reloading them.

Where a page repeats a question whose choices are already known from a good page, write the letters into the saved
text and parse it again. A list runs to the next blank line, as the page text has it, so a list that gained a
choice is not cut short. Text with no known match is left alone and counted, so the page can be reloaded.
"""
import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from usajq.parse_usastaffing import ASSESSMENT_RE, FIXED_SECTIONS, NUMBER_ALONE_RE  # noqa: E402

LETTERED = re.compile(r"^\s*[A-Z]\.\s")


def norm(s):
    return " ".join(s.split())


def known_blocks(rows):
    """rows: (question_text, [choice text]) from good pages. Returns {question lines + choice lines: choice counts}."""
    good = collections.defaultdict(set)
    for text, options in rows:
        q = [norm(x) for x in text.split("\n") if x.strip()]
        if q and options:
            good[tuple(q + [norm(o) for o in options])].add(len(options))
    return dict(good)


def _boundary(s):
    return bool(NUMBER_ALONE_RE.match(s)) or s.lower() in FIXED_SECTIONS or bool(ASSESSMENT_RE.match(s))


def reletter(raw, good, longest=None):
    """Return (text with letters added, questions repaired, questions left unknown)."""
    longest = longest or max(map(len, good), default=0)
    lines = raw.split("\n")
    found = unknown = 0
    i = 0
    while i < len(lines):
        if not NUMBER_ALONE_RE.match(lines[i].strip()):
            i += 1
            continue
        j = i + 1
        while j < len(lines) and not _boundary(lines[j].strip()):
            j += 1
        idx = [k for k in range(i + 1, j) if lines[k].strip()]
        txt = [norm(lines[k]) for k in idx]
        start = None
        for n in range(min(len(txt), longest), 1, -1):  # the longest known block that starts this question
            hit = good.get(tuple(txt[:n]))
            if hit and len(hit) == 1:
                start = idx[n - next(iter(hit))]
                break
        if start is None:
            for a in range(1, len(txt) - 1):
                if txt[a] == "Yes" and txt[a + 1] == "No":
                    start = idx[a]
                    break
        if start is not None:
            found += 1
            k, p = start, 0
            while k < j and lines[k].strip():
                if not LETTERED.match(lines[k]):
                    lines[k] = f"{chr(65 + min(p, 25))}. {lines[k].strip()}"
                k, p = k + 1, p + 1
        elif len(txt) > 1 and not any(LETTERED.match(t) for t in txt):
            unknown += 1
        i = j
    return "\n".join(lines), found, unknown
