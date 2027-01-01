#!/usr/bin/env python3
"""Apply repair_choices to the published part files. Writes new copies locally; --upload replaces them in one commit.

    python3 scripts/apply_repair.py --before 2027-01-01T19:00          # pages read before the fix
    python3 scripts/apply_repair.py --before 2027-01-01T19:00 --upload

A page is changed only when the repair gives it at least as many questions and choices as before. Repaired pages
get method "live+matched". raw_text stays as the page was saved. Pages that still have something unknown are listed
in data/refetch_choices.csv.
"""
import argparse
import collections
import os
import shutil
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
from repair_choices import known_blocks, reletter  # noqa: E402

TABLES = ("questionnaires", "questions", "sections")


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True, help="repair pages with retrieved_at earlier than this")
    ap.add_argument("--upload", action="store_true")
    args = ap.parse_args()
    from huggingface_hub import CommitOperationAdd, HfApi, snapshot_download

    api = HfApi(token=os.environ.get("HF_TOKEN"))
    rev = api.dataset_info(config.HF_DATASET).sha
    old = Path(snapshot_download(config.HF_DATASET, repo_type="dataset", revision=rev, allow_patterns=["data/*", "README.md"]))
    work = config.BUILD_DIR / f"repair-{rev[:8]}"
    backup, new = work / "before", work / "after"
    if not backup.exists():
        shutil.copytree(old, backup)
    shutil.rmtree(new, ignore_errors=True)
    tags = sorted(p.name for p in (old / "data" / "questionnaires").glob("*.parquet"))

    good_rows = []
    for tag in tags:
        qn = pq.read_table(old / "data/questionnaires" / tag, columns=["questionnaire_id", "retrieved_at"])
        good = {i for i, t in zip(qn["questionnaire_id"].to_pylist(), qn["retrieved_at"].to_pylist()) if not t or t >= args.before}
        if not good:
            continue
        k = pq.read_table(old / "data/questions" / tag, columns=["questionnaire_id", "question_text", "options"]).to_pylist()
        good_rows += [(x["question_text"], [o["text"] for o in x["options"]]) for x in k if x["questionnaire_id"] in good and x["options"]]
    good = known_blocks(good_rows)
    longest = max(map(len, good))
    print("known question-and-choice blocks:", len(good))

    stats, refetch, changed_files = collections.Counter(), [], []
    for tag in tags:
        t = {n: pq.read_table(old / "data" / n / tag) for n in TABLES}
        have = collections.defaultdict(lambda: [0, 0])
        for i, n in zip(t["questions"]["questionnaire_id"].to_pylist(), t["questions"]["n_options"].to_pylist()):
            have[i][0] += 1
            have[i][1] += n
        nrows, qrows, srows, changed = t["questionnaires"].to_pylist(), [], [], set()
        for row in nrows:
            when, qid, portal = row["retrieved_at"], row["questionnaire_id"], row["portal"]
            if not when or when >= args.before or portal != "usastaffing" or not str(row["parse_status"]).startswith("ok"):
                continue
            stats["pages looked at"] += 1
            text, found, unknown = reletter(row["raw_text"], good, longest)
            if unknown:
                refetch.append(qid)
            if not found:
                continue
            r = parse(text)
            n_q, n_o = len(r["questions"]), sum(q["n_options"] for q in r["questions"])
            if n_q < have[qid][0] or n_o < have[qid][1]:
                stats["pages left alone: repair gave fewer"] += 1
                refetch.append(qid)
                continue
            changed.add(qid)
            row.update(method="live+matched", parse_status=r["parse_status"], n_questions=n_q, n_sections=len(r["sections"]))
            qrows += question_rows(qid, portal, r)
            srows += [{"questionnaire_id": qid, "portal": portal, **s} for s in r["sections"]]
            stats["pages repaired"] += 1
        if not changed:
            continue
        out = {"questionnaires": pa.Table.from_pylist(nrows, schema=t["questionnaires"].schema),
               "questions": replace(t["questions"], changed, qrows), "sections": replace(t["sections"], changed, srows)}
        for n in TABLES:
            (new / "data" / n).mkdir(parents=True, exist_ok=True)
            pq.write_table(out[n], new / "data" / n / tag, compression="zstd", compression_level=6)
            changed_files.append(f"data/{n}/{tag}")
        stats["questions before"] += t["questions"].num_rows
        stats["questions after"] += out["questions"].num_rows
    (ROOT / "data" / "refetch_choices.csv").write_text("questionnaire_id\n" + "".join(f"{i}\n" for i in sorted(set(refetch))))
    print(dict(stats), "| files changed:", len(changed_files), "| pages to reload:", len(set(refetch)))
    print("revision read:", rev, "| work folder:", work)

    # checks on what was written, against the copy of what is published
    import duckdb
    c = duckdb.connect()
    def files(root, n):
        return [str(new / "data" / n / x) if (new / "data" / n / x).exists() and root == "after" else str(backup / "data" / n / x) for x in tags]
    problems = []
    for label in ("before", "after"):
        for n in TABLES:
            c.execute(f"create or replace view {label}_{n} as select * from read_parquet({files(label, n)}, union_by_name=true)")
    one = lambda s: c.execute(s).fetchone()[0]
    for label in ("before", "after"):
        print(label, {n: one(f"select count(*) from {label}_{n}") for n in TABLES},
              "free text:", one(f"select count(*) from {label}_questions where question_type='free_text'"))
    if one("select count(*) from (select questionnaire_id, portal, raw_text, retrieved_at from before_questionnaires except all select questionnaire_id, portal, raw_text, retrieved_at from after_questionnaires)"):
        problems.append("a page, its text or its read time changed")
    if one("select count(*) from after_questionnaires") != one("select count(*) from before_questionnaires"):
        problems.append("the number of pages changed")
    if one("select count(*) - count(distinct question_id || portal) from after_questions"):
        problems.append("question ids repeat")
    if one("select count(*) from after_questionnaires q left join (select questionnaire_id, portal, count(*) n from after_questions group by 1,2) k using(questionnaire_id, portal) where q.n_questions <> coalesce(k.n, 0)"):
        problems.append("n_questions disagrees with the question rows")
    if one("select count(*) from (select * from before_questions k where questionnaire_id in (select questionnaire_id from before_questionnaires where method <> 'live+matched' and questionnaire_id not in (select questionnaire_id from after_questionnaires where method='live+matched')) except all select * from after_questions)"):
        problems.append("rows of a page that was not repaired changed")
    if problems:
        print("PROBLEMS:", problems)
        return 1
    print("checks passed")
    if args.upload:
        if api.dataset_info(config.HF_DATASET).sha != rev:
            print("STOP: the dataset changed while this ran; run it again")
            return 1
        ops = [CommitOperationAdd(path_in_repo=f, path_or_fileobj=str(new / f)) for f in changed_files]
        info = api.create_commit(config.HF_DATASET, ops, repo_type="dataset", parent_commit=rev,
                                 commit_message=f"Repair answer choices on {stats['pages repaired']:,} pages (method live+matched)")
        print("uploaded:", info.oid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
