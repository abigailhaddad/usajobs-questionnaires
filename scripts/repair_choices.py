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

FIXED_AT = "2027-01-01T19:00"  # pages read before this were saved without choice letters
LETTERED = re.compile(r"^\s*[A-Z]\.\s")


def norm(s):
    return " ".join(s.split())


def known_blocks(rows):
    """rows: (question_text, [choice text]) from good pages. Returns {question lines + choice lines: choice counts}.
    A count of 0 marks text of two or more lines that really is free text, so its page needn't be reloaded."""
    good = collections.defaultdict(set)
    for text, options in rows:
        q = [norm(x) for x in text.split("\n") if x.strip()]
        if q and options:
            good[tuple(q + [norm(o) for o in options])].add(len(options))
        elif len(q) > 1:
            good[tuple(q)].add(0)
    return dict(good)


def _boundary(s):
    return bool(NUMBER_ALONE_RE.match(s)) or s.lower() in FIXED_SECTIONS or bool(ASSESSMENT_RE.match(s))


def reletter(raw, good, longest=None, seen=None):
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
        start, free = None, False
        for n in range(min(len(txt), longest), 1, -1):  # the longest known block that starts this question
            hit = good.get(tuple(txt[:n]))
            if not hit:
                continue
            counts = hit - {0}
            if len(counts) == 1:
                start = idx[n - next(iter(counts))]
                break
            if not counts and n >= len(txt) - 1:  # free text, allowing one trailing heading
                free = True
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
        elif not free and len(txt) > 1 and not any(LETTERED.match(t) for t in txt):
            unknown += 1
            if seen is not None:
                seen.add(tuple(txt))
        i = j
    return "\n".join(lines), found, unknown


def reload_order(unknown):
    """unknown: {page id: set of blocks nothing is known about}. Pages that teach blocks shared with other pages
    come first, so each reload repairs as many other pages as possible; every listed page is in the result."""
    counts = collections.Counter(b for blocks in unknown.values() for b in blocks)
    shared = {i: {b for b in blocks if counts[b] > 1} for i, blocks in unknown.items()}
    first, later, covered = [], [], set()
    for i in sorted(unknown, key=lambda i: (-sum(counts[b] for b in shared[i]), i)):
        if shared[i] - covered:
            first.append(i)
            covered |= shared[i]
        else:
            later.append(i)
    return first + later
