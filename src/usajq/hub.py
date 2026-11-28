"""One Hugging Face commit, tried again on errors that a second try can fix.

Retried: the Hub's "LFS pointer pointed to a file that does not exist" rejection (2026-11-12, run
43246945240, about 0.2 seconds after hf_xet reported the upload finished), rate limits and server errors
(429, 5xx), and dropped connections. huggingface_hub retries its own file uploads but not the commit
request. A rejected commit writes nothing, and each try gets fresh operations (so files are uploaded
again), so trying again is safe. Any other error, or the same error after the last try, is raised.
"""
import time

from . import config

RETRY_WAITS = (10, 30, 90)
RETRY_STATUS = {429, 500, 502, 503, 504}


def retryable(e) -> bool:
    if "LFS pointer" in str(e):
        return True
    status = getattr(getattr(e, "response", None), "status_code", None)
    if status is not None:
        return status in RETRY_STATUS
    if isinstance(e, (ConnectionError, TimeoutError)):
        return True
    return (type(e).__module__ or "").split(".")[0] in ("httpx", "httpx2", "httpcore", "requests", "urllib3")


def commit_with_retry(api, make_operations, message, waits=RETRY_WAITS, sleep=time.sleep):
    for i in range(len(waits) + 1):
        try:
            return api.create_commit(repo_id=config.HF_DATASET, repo_type="dataset",
                                     operations=make_operations(), commit_message=message)
        except Exception as e:
            if i == len(waits) or not retryable(e):
                raise
            print(f"commit failed ({e.__class__.__name__}: {str(e).splitlines()[-1][:200]}); "
                  f"trying again in {waits[i]}s ({i + 1} of {len(waits)})", flush=True)
            sleep(waits[i])
