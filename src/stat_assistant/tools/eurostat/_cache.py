import logging
import shutil
import time
import urllib.request

logger = logging.getLogger("eurostat/_cache.py")


def download(url, path, timeout=60):
    logger.info("Downloading %s to %s", url, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with urllib.request.urlopen(url, timeout=timeout) as response, open(tmp_path, "wb") as f:
        shutil.copyfileobj(response, f)
    tmp_path.replace(path)  # atomic swap so a failed download never corrupts the cache


def ensure_cached(url, path, max_age_seconds):
    """Download url to path if it is missing or older than max_age_seconds, and return path.

    A failed refresh keeps the stale copy; only a failed first download raises (OSError).
    """
    if not path.exists():
        download(url, path)
    elif time.time() - path.stat().st_mtime > max_age_seconds:
        try:
            download(url, path)
        except OSError:
            logger.warning("Failed to refresh cached %s; using stale copy at %s", url, path)
    return path
