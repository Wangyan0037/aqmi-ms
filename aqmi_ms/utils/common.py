import os
import shutil
import time


def normalize_relative_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    while normalized.startswith("/"):
        normalized = normalized[1:]
    return normalized


def normalize_s3_prefix(prefix: str) -> str:
    normalized_prefix = prefix.replace("\\", "/")
    while normalized_prefix.startswith("/"):
        normalized_prefix = normalized_prefix[1:]
    if not normalized_prefix.endswith("/"):
        normalized_prefix += "/"
    return normalized_prefix


def safe_remove_path(path, retries=3, delay_seconds=0.5):
    """Remove a file or directory if it exists."""
    if not path:
        return

    last_error = None
    for attempt in range(retries + 1):
        if not os.path.exists(path):
            return

        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            return
        except (PermissionError, OSError) as exc:
            last_error = exc
            if attempt >= retries:
                raise
            time.sleep(delay_seconds)

    if last_error is not None:
        raise last_error


def copy_file(src_path, dst_path, ensure_parent=False):
    """Copy a file with metadata preserved.

    Returns True when a copy was performed, or False when source and destination
    resolve to the same path.
    """
    if not src_path or not dst_path:
        raise ValueError("Both src_path and dst_path are required.")

    if not os.path.exists(src_path):
        raise FileNotFoundError(src_path)

    if os.path.abspath(src_path) == os.path.abspath(dst_path):
        return False

    if ensure_parent:
        parent_dir = os.path.dirname(dst_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

    shutil.copy2(src_path, dst_path)
    return True
