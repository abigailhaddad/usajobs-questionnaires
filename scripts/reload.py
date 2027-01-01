#!/usr/bin/env python3
"""Reload the next pages in data/refetch_choices.csv (pages whose answer choices couldn't be repaired).

    python3 scripts/reload.py --limit 2500 --raw-dir build/reload_raw

Same pace, daily cap and stop-on-refusal as backfill.py. The list is rewritten by apply_repair.py, which drops a
page once its reloaded copy is published, so nothing else needs to remember what is done. A page that is gone
(not_found) or errors twice is skipped and keeps its repaired text.
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from usajq import config  # noqa: E402
from usajq import fetch  # noqa: E402
from repair_choices import FIXED_AT  # noqa: E402


def pick(ids, latest, errors, limit):
    """The first `limit` ids still worth asking for. latest/errors: fetch.State's records."""
    out = []
    for i in ids:
        rec = latest.get(("usastaffing", i))
        if rec and rec["ts"] >= FIXED_AT:
            # still listed after three tries: gone, erroring, or not parsing
            if rec["outcome"] == "not_found" or errors.get(("usastaffing", i), 0) >= 2 or rec.get("attempts", 1) >= 3:
                continue
        out.append(i)
        if len(out) >= limit:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=2500)
    ap.add_argument("--list", default=str(ROOT / "data" / "refetch_choices.csv"))
    ap.add_argument("--raw-dir", default=str(config.BUILD_DIR / "reload_raw"))
    args = ap.parse_args()
    ids = Path(args.list).read_text().split()[1:]
    state = fetch.State()
    budget = fetch.todays_budget(state, args.limit) if args.limit > 0 else 0
    chosen = pick(ids, state.latest, state.errors, budget)
    print(f"to reload: {len(ids)}; selected today: {len(chosen)}")
    if not chosen:
        return 0
    try:
        counts = asyncio.run(fetch.fetch_usastaffing([(i, fetch.usastaffing_url(i)) for i in chosen], Path(args.raw_dir), state))
    except fetch.Blocked as e:
        print("STOPPED:", e)
        return fetch.EXIT_BLOCKED
    except fetch.NoContent as e:
        print("STOPPED:", e)
        return fetch.EXIT_NO_CONTENT
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
