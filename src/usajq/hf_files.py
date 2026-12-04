"""Read Hugging Face files whole, then work on the local copy.

Reading a parquet file over hf:// or a /resolve/ URL (DuckDB read_parquet, HfFileSystem, pyarrow with fsspec)
sends a separate request for the footer and for every row group and column, and every one counts against the
account's limit of 5,000 resolver requests per 5 minutes, shared by every job that uses the account. The
2026-12-04 rate-limit hit came from this. Here a folder of part files comes down in one snapshot_download call
(one request to list the repository, then one download per file) and a single file in one hf_hub_download.
Both cache by commit, so a second script in the same run, or the same commit again, makes no file requests.
"""
from pathlib import Path


def download_parts(repo_id, prefix, suffix=".parquet", repo_type="dataset"):
    """Download every file under `prefix` ending in `suffix` and return [(path in repo, local Path)], sorted.

    An empty list if the repository has none. RepositoryNotFoundError, as for any other repository error, is
    raised as is (a missing repository is not an empty one: callers tell them apart).
    """
    from huggingface_hub import snapshot_download

    root = Path(snapshot_download(repo_id, repo_type=repo_type, allow_patterns=[f"{prefix}*"]))
    found = []
    for p in root.rglob(f"*{suffix}"):
        rel = p.relative_to(root).as_posix()
        if rel.startswith(prefix) and p.is_file():
            found.append((rel, p))
    return sorted(found)


def download_file(repo_id, filename, local_dir, repo_type="dataset"):
    """Download one file (a single GET) into `local_dir` and return its Path. A missing file raises
    EntryNotFoundError, as a read of it over hf:// would have raised an error."""
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(repo_id, filename, repo_type=repo_type, local_dir=str(local_dir)))
