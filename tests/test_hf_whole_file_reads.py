"""Hugging Face reads are whole-file downloads of the part files, never DuckDB or fsspec range reads.

Nothing here touches the network: huggingface_hub's snapshot_download and hf_hub_download are replaced by fakes
that serve a local folder and count the calls.
"""
import importlib.util
import shutil
import sys
from pathlib import Path

import duckdb
import huggingface_hub
import pandas as pd
import pytest
from huggingface_hub.errors import EntryNotFoundError, RepositoryNotFoundError

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "src"))
from usajq import config, hf_files  # noqa: E402


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeHub:
    """A repository as a local folder. `calls` records every request-making call."""

    def __init__(self, tmp_path, monkeypatch, exists=True):
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        self.exists = exists
        self.calls = []
        monkeypatch.setattr(huggingface_hub, "snapshot_download", self.snapshot_download)
        monkeypatch.setattr(huggingface_hub, "hf_hub_download", self.hf_hub_download)

    def add(self, path, df):
        p = self.repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(df, str):
            p.write_text(df)
        else:
            df.to_parquet(p, index=False)

    def snapshot_download(self, repo_id, repo_type=None, allow_patterns=None, **kw):
        self.calls.append(("snapshot_download", repo_id, tuple(allow_patterns or ())))
        if not self.exists:
            raise RepositoryNotFoundError.__new__(RepositoryNotFoundError)
        snap = self.repo.parent / "snap"
        shutil.rmtree(snap, ignore_errors=True)
        for p in self.repo.rglob("*"):
            rel = p.relative_to(self.repo).as_posix()
            if p.is_file() and any(Path(rel).match(pat) or rel.startswith(pat.rstrip("*")) for pat in allow_patterns):
                (snap / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(p, snap / rel)
        snap.mkdir(exist_ok=True)
        return str(snap)

    def hf_hub_download(self, repo_id, filename, repo_type=None, local_dir=None, **kw):
        self.calls.append(("hf_hub_download", repo_id, filename))
        src = self.repo / filename
        if not src.exists():
            raise EntryNotFoundError("404")
        dest = Path(local_dir) / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dest)
        return str(dest)


def q(portal, ids):
    return pd.DataFrame({"portal": portal, "questionnaire_id": ids, "raw_text": ["t"] * len(ids)})


def test_download_parts_is_one_call_and_filters_by_prefix(tmp_path, monkeypatch):
    hub = FakeHub(tmp_path, monkeypatch)
    hub.add("data/questionnaires/part-b.parquet", q("usastaffing", ["2"]))
    hub.add("data/questionnaires/part-a.parquet", q("usastaffing", ["1"]))
    hub.add("data/questions/part-a.parquet", q("usastaffing", ["9"]))
    hub.add("README.md", "card")
    got = hf_files.download_parts("x/y", "data/questionnaires/")
    assert [rel for rel, _ in got] == ["data/questionnaires/part-a.parquet", "data/questionnaires/part-b.parquet"]
    assert all(p.is_file() for _, p in got)
    assert hub.calls == [("snapshot_download", "x/y", ("data/questionnaires/*",))]


def test_download_parts_empty_and_missing_repo_are_different(tmp_path, monkeypatch):
    FakeHub(tmp_path, monkeypatch)
    assert hf_files.download_parts("x/y", "data/questionnaires/") == []
    (tmp_path / "none").mkdir()
    FakeHub(tmp_path / "none", monkeypatch, exists=False)
    with pytest.raises(RepositoryNotFoundError):
        hf_files.download_parts("x/y", "data/questionnaires/")


def test_published_ids_writes_every_published_id_from_one_download(tmp_path, monkeypatch):
    hub = FakeHub(tmp_path, monkeypatch)
    hub.add("data/questionnaires/part-1.parquet", q("usastaffing", ["10", "11"]))
    hub.add("data/questionnaires/part-2.parquet", q("monster", ["7"]))
    monkeypatch.setattr(config, "BUILD_DIR", tmp_path / "build")
    load_script("published_ids").main()
    got = sorted((tmp_path / "build" / "have.csv").read_text().split())
    assert got == ["monster,7", "usastaffing,10", "usastaffing,11"]
    assert len(hub.calls) == 1


def test_published_ids_falls_back_when_the_dataset_is_missing_or_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BUILD_DIR", tmp_path / "build")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "collected_ids_2025_release.csv").write_text("usastaffing,1\n")
    for exists in (False, True):
        sub = tmp_path / f"hub{exists}"
        sub.mkdir()
        FakeHub(sub, monkeypatch, exists=exists)
        load_script("published_ids").main()
        assert (tmp_path / "build" / "have.csv").read_text() == "usastaffing,1\n"


def test_remote_overlap_counts_ids_already_published(tmp_path, monkeypatch):
    hub = FakeHub(tmp_path, monkeypatch)
    hub.add("data/questionnaires/part-1.parquet", q("usastaffing", ["1", "2", "3"]))
    rel = tmp_path / "rel"
    rel.mkdir()
    q("usastaffing", ["3", "4"]).to_parquet(rel / "questionnaires.parquet")
    files, n = load_script("publish_to_hf").remote_overlap(rel)
    assert n == 1 and [r for r, _ in files] == ["data/questionnaires/part-1.parquet"]
    assert len(hub.calls) == 1


def test_remote_overlap_missing_repo_is_none_and_empty_repo_is_empty(tmp_path, monkeypatch):
    sub = tmp_path / "a"; sub.mkdir()
    FakeHub(sub, monkeypatch, exists=False)
    assert load_script("publish_to_hf").remote_overlap(tmp_path) == (None, 0)
    sub = tmp_path / "b"; sub.mkdir()
    FakeHub(sub, monkeypatch)
    assert load_script("publish_to_hf").remote_overlap(tmp_path) == ([], 0)


def test_inventory_month_is_one_download_then_deleted(tmp_path, monkeypatch):
    hub = FakeHub(tmp_path, monkeypatch)
    text = "apply at https://www.usajobs.gov/ViewQuestionnaire/123 now"
    hub.add("data/2026_11.parquet", pd.DataFrame({
        "usajobsControlNumber": [1, 2], "announcementNumber": ["a", "b"], "hiringAgencyName": ["A", "B"],
        "positionOpenDate": ["2026-11-01", "2026-11-02"], "vendor": ["v", "v"], "occupationalSeries": ["1", "2"],
        "text": [text, "no link"]}))
    monkeypatch.setattr(config, "BUILD_DIR", tmp_path / "build")
    inv = load_script("inventory")
    parts = tmp_path / "parts"
    parts.mkdir()
    assert inv.one_month(duckdb.connect(), "data/2026_11.parquet", parts=parts) == "ok"
    rows = duckdb.connect().execute(f"select portal, url from '{parts}/2026_11.parquet'").fetchall()
    assert rows == [("usastaffing", "https://www.usajobs.gov/ViewQuestionnaire/123")]
    assert (parts / "2026_11.counts").read_text() == "2,1\n"
    assert hub.calls == [("hf_hub_download", config.ANNOUNCEMENTS_DATASET, "data/2026_11.parquet")]
    assert not (tmp_path / "build" / "inventory_download").exists()


def test_inventory_missing_month_raises_as_a_missing_file_did(tmp_path, monkeypatch):
    FakeHub(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "BUILD_DIR", tmp_path / "build")
    parts = tmp_path / "parts"
    parts.mkdir()
    with pytest.raises(EntryNotFoundError):
        load_script("inventory").one_month(duckdb.connect(), "data/2099_01.parquet", parts=parts)
    assert list(parts.iterdir()) == []


def test_no_script_reads_hugging_face_over_hf_urls():
    for name in ("published_ids", "publish_to_hf", "build_explorer_file", "inventory"):
        src = (ROOT / "scripts" / f"{name}.py").read_text()
        assert "hf://" not in src.replace("not DuckDB range reads over hf://", "").replace("not over hf://", ""), name
        assert "httpfs" not in src, name
