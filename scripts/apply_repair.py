#!/usr/bin/env python3
"""Apply repair_choices to the published part files. Writes new copies locally; --upload replaces them in one commit.

    python3 scripts/apply_repair.py                                     # write new files locally and check them
    python3 scripts/apply_repair.py --replace build/reload_batch --upload   # first swap in reloaded pages

A page is changed only when the repair gives it at least as many questions and choices as before. Repaired pages
get method "live+matched". raw_text stays as the page was saved. Pages that still have something unknown are listed
in data/refetch_choices.csv, in the order scripts/reload.py should reload them.

--replace takes a folder build_release.py wrote from reloaded pages: each replaces its old rows where they are, so
no page appears twice. What the reload teaches is then used on the other pages.
"""
import argparse
import collections
import os
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from usajq import config  # noqa: E402
from usajq.parse_usastaffing import parse  # noqa: E402
from repair_choices import FIXED_AT, known_blocks, reletter, reload_order  # noqa: E402

TABLES = ("questionnaires", "questions", "sections")
# Facts about the announcements that linked a page. A reload doesn't look them up again, so the old ones are kept.
KEEP = ("source_url", "link_found_at", "n_announcements", "usajobs_control_numbers", "hiring_agency", "occupation_series")


def question_rows(qid, portal, r):
    return [{"questionnaire_id": qid, "portal": portal, "question_id": f"{qid}-{n:03d}", "question_ordinal": n,
             "block_index": q["block_index"], "section": q["section"], "section_kind": q["section_kind"],
             "question_number": q["question_number"], "question_text": q["question_text"],
             "question_type": q["question_type"], "n_options": q["n_options"],
             "options": [{"letter": o["letter"], "text": o["text"]} for o in q["options"]],
             "options_lettered": q["options_lettered"], "trailing_text": q["trailing_text"],
             "announcement_number": r["announcement_number"], "agency": r["agency"]}
            for n, q in enumerate(r["questions"], 1)]


def replace(table, changed_ids, rows):
    """`table` without the rows of changed_ids, plus `rows`, in the same schema."""
    keep = table.filter(pc.invert(pc.is_in(table["questionnaire_id"], value_set=pa.array(list(changed_ids), pa.string()))))
    return pa.concat_tables([keep, pa.Table.from_pylist(rows, schema=table.schema)])


def signature(rows):
    return [(x["question_text"], tuple(o["text"] for o in x["options"])) for x in sorted(rows, key=lambda x: x["question_ordinal"])]


def swap_in(t, batch):
    """t: one tag's three tables. batch: {table name: {page: [rows]}} for reloaded pages. Returns (tables, swapped ids)."""
    nrows = t["questionnaires"].to_pylist()
    ids = set()
    for n, row in enumerate(nrows):
        new = batch["questionnaires"].get(row["questionnaire_id"])
        if not new or row["portal"] != "usastaffing" or not str(new[0]["parse_status"]).startswith("ok"):
            continue
        nrows[n] = {**new[0], **{k: row[k] for k in KEEP if new[0].get(k) is None and k in row}}
        ids.add(row["questionnaire_id"])
    if not ids:
        return t, ids
    out = {"questionnaires": pa.Table.from_pylist(nrows, schema=t["questionnaires"].schema)}
    for name in ("questions", "sections"):
        out[name] = replace(t[name], ids, [x for i in sorted(ids) for x in batch[name].get(i, [])])
    return out, ids


def check_tag(before, after, repaired):
    """Problems with one tag's new tables."""
    problems = []
    cols = ["questionnaire_id", "portal", "raw_text", "retrieved_at"]
    if not before["questionnaires"].select(cols).equals(after["questionnaires"].select(cols)):
        problems.append("a page, its text or its read time changed during the repair")
    ids = after["questions"]["question_id"].to_pylist()
    if len(ids) != len(set(ids)):
        problems.append("question ids repeat")
    counts = collections.Counter(after["questions"]["questionnaire_id"].to_pylist())
    if any(x["n_questions"] != counts[x["questionnaire_id"]] for x in after["questionnaires"].to_pylist()):
        problems.append("n_questions disagrees with the question rows")
    ids = pa.array(sorted(repaired), pa.string())
    untouched = lambda t: (t["questions"].filter(pc.invert(pc.is_in(t["questions"]["questionnaire_id"], value_set=ids)))
                           .select(["question_id", "question_text", "n_options"]).sort_by("question_id"))
    if not untouched(before).equals(untouched(after)):
        problems.append("rows of a page that was not repaired changed")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", default=FIXED_AT, help="repair pages with retrieved_at earlier than this")
    ap.add_argument("--replace", help="folder from build_release.py with reloaded pages")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()
    from huggingface_hub import CommitOperationAdd, HfApi, snapshot_download

    api = HfApi(token=os.environ.get("HF_TOKEN"))
    rev = api.dataset_info(config.HF_DATASET).sha
    old = Path(snapshot_download(config.HF_DATASET, repo_type="dataset", revision=rev, allow_patterns=["data/*"]))
    new = config.BUILD_DIR / "repair"
    tags = sorted(p.name for p in (old / "data" / "questionnaires").glob("*.parquet"))

    batch = {n: collections.defaultdict(list) for n in TABLES}
    if args.replace:
        for n in TABLES:
            p = Path(args.replace) / f"{n}.parquet"
            if p.exists():
                for x in pq.read_table(p).to_pylist():
                    batch[n][x["questionnaire_id"]].append(x)

    # what is known: every question with choices on a page read with its letters
    good_rows = [(x["question_text"], [o["text"] for o in x["options"]]) for rows in batch["questions"].values() for x in rows]
    for tag in tags:
        qn = pq.read_table(old / "data/questionnaires" / tag, columns=["questionnaire_id", "retrieved_at"])
        good = {i for i, t in zip(qn["questionnaire_id"].to_pylist(), qn["retrieved_at"].to_pylist()) if not t or t >= args.before}
        if not good:
            continue
        k = pq.read_table(old / "data/questions" / tag, columns=["questionnaire_id", "question_text", "options"]).to_pylist()
        good_rows += [(x["question_text"], [o["text"] for o in x["options"]]) for x in k if x["questionnaire_id"] in good]
    good = known_blocks(good_rows)
    longest = max(map(len, good))
    print("known question-and-choice blocks:", len(good))

    stats, unknown_by_page, outputs, problems, all_pages = collections.Counter(), {}, [], [], []
    for tag in tags:
        t = {n: pq.read_table(old / "data" / n / tag) for n in TABLES}
        t, swapped = swap_in(t, batch)
        stats["pages reloaded"] += len(swapped)
        current = collections.defaultdict(list)
        for x in t["questions"].to_pylist():
            current[x["questionnaire_id"]].append(x)
        nrows, qrows, srows, repaired = t["questionnaires"].to_pylist(), [], [], set()
        for row in nrows:
            when, qid, portal = row["retrieved_at"], row["questionnaire_id"], row["portal"]
            all_pages.append((portal, qid))
            if not when or when >= args.before or portal != "usastaffing" or not str(row["parse_status"]).startswith("ok"):
                continue
            seen = set()
            text, found, _ = reletter(row["raw_text"], good, longest, seen)
            if seen:
                unknown_by_page[qid] = seen
            if not found:
                continue
            r = parse(text)
            rows = question_rows(qid, portal, r)
            now = current[qid]
            if len(rows) < len(now) or sum(x["n_options"] for x in rows) < sum(x["n_options"] for x in now):
                stats["pages left alone: repair gave fewer"] += 1
                unknown_by_page.setdefault(qid, set())
                continue
            if row["method"] == "live+matched" and signature(rows) == signature(now):
                continue
            repaired.add(qid)
            row.update(method="live+matched", parse_status=r["parse_status"], n_questions=len(rows), n_sections=len(r["sections"]))
            qrows += rows
            srows += [{"questionnaire_id": qid, "portal": portal, **x} for x in r["sections"]]
        stats["pages repaired"] += len(repaired)
        if not repaired and not swapped:
            continue
        after = t
        if repaired:
            after = {"questionnaires": pa.Table.from_pylist(nrows, schema=t["questionnaires"].schema),
                     "questions": replace(t["questions"], repaired, qrows), "sections": replace(t["sections"], repaired, srows)}
        problems += [f"{tag}: {p}" for p in check_tag(t, after, repaired)]
        for n in TABLES:
            (new / "data" / n).mkdir(parents=True, exist_ok=True)
            pq.write_table(after[n], new / "data" / n / tag, compression="zstd", compression_level=6)
            outputs.append(f"data/{n}/{tag}")

    if len(all_pages) != len(set(all_pages)):
        problems.append("a page appears twice")
    order = reload_order(unknown_by_page)
    print(dict(stats), "| files changed:", len(outputs), "| pages still to reload:", len(order), "| revision read:", rev[:8])
    if problems:
        print("PROBLEMS:", problems[:20])
        return 1
    print("checks passed")
    if args.upload and outputs:
        ops = [CommitOperationAdd(path_in_repo=f, path_or_fileobj=str(new / f)) for f in outputs]
        info = api.create_commit(config.HF_DATASET, ops, repo_type="dataset", parent_commit=rev,  # refuses if it moved
                                 commit_message=f"Choices: {stats['pages reloaded']:,} pages reloaded, {stats['pages repaired']:,} repaired")
        print("uploaded:", info.oid)
    if args.upload or not args.replace:
        (ROOT / "data" / "refetch_choices.csv").write_text("questionnaire_id\n" + "".join(f"{i}\n" for i in order))
    return 0


if __name__ == "__main__":
    sys.exit(main())
