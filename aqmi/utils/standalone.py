import json
import os
import shutil
import tempfile
import time
from datetime import datetime
from typing import Optional, Tuple
from uuid import uuid4

from osgeo import gdal

from aqmi.utils.common import normalize_relative_path, safe_remove_path
from aqmi.utils.text import split_fetch


MANIFEST_FILENAME = "manifest.json"
MANIFEST_VERSION = 1
LOCK_POLL_INTERVAL_SECONDS = 0.5


class StandaloneTaskLockError(RuntimeError):
    pass


class StandaloneTaskLock:
    def __init__(self, config, task_id: str, owner: str, timeout_seconds: float = 0):
        self.config = config
        self.task_id = task_id
        self.owner = owner
        self.timeout_seconds = timeout_seconds
        self.lock_path = os.path.join(get_standalone_cache_root(config), f"{task_id}.lock")
        self.token = uuid4().hex
        self.acquired = False

    def acquire(self):
        os.makedirs(get_standalone_cache_root(self.config), exist_ok=True)
        deadline = time.monotonic() + self.timeout_seconds

        while True:
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    payload = {
                        "taskId": self.task_id,
                        "owner": self.owner,
                        "token": self.token,
                        "pid": os.getpid(),
                        "createdAt": datetime.now().isoformat(timespec="seconds"),
                    }
                    os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                finally:
                    os.close(fd)
                self.acquired = True
                return self
            except FileExistsError:
                if self._remove_stale_lock():
                    continue
                if time.monotonic() >= deadline:
                    raise StandaloneTaskLockError(
                        f"standalone task is already running: {self.task_id}"
                    )
                time.sleep(LOCK_POLL_INTERVAL_SECONDS)

    def release(self):
        if not self.acquired:
            return
        try:
            if not self._is_owned_lock():
                return
            safe_remove_path(self.lock_path)
        finally:
            self.acquired = False

    def _is_owned_lock(self) -> bool:
        try:
            with open(self.lock_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except FileNotFoundError:
            return False
        except Exception:
            return False

        return payload.get("token") == self.token

    def _remove_stale_lock(self) -> bool:
        try:
            lock_age = time.time() - os.path.getmtime(self.lock_path)
        except FileNotFoundError:
            return True

        if lock_age < get_standalone_stale_seconds(self.config):
            return False

        safe_remove_path(self.lock_path)
        return True


def acquire_standalone_task_lock(config, task_id: str, owner: str, timeout_seconds: float = 0) -> StandaloneTaskLock:
    return StandaloneTaskLock(config, task_id, owner, timeout_seconds).acquire()


def get_standalone_cache_root(config) -> str:
    return os.path.join(config.base_path, "standalone_cache")


def is_standalone_enabled(config) -> bool:
    return bool(getattr(config.standalone, "enabled", False))


def get_standalone_stale_seconds(config) -> int:
    stale_seconds = getattr(config.standalone, "staleSeconds", None)
    if stale_seconds is None:
        return 240 * 60 * 60

    try:
        stale_seconds = int(stale_seconds)
    except (TypeError, ValueError):
        return 240 * 60 * 60

    return max(stale_seconds, 1)


def get_standalone_task_cache_dir(config, task_id: str) -> str:
    return os.path.join(get_standalone_cache_root(config), task_id)


def get_extract_tif_filename(region_name: str, region_code: str) -> str:
    return f"{split_fetch(region_name, '/', True)}_{region_code}_extract.tif"


def prepare_standalone_joint_cache(resource, quality_dir: str, config) -> str:
    source_joint_dir = os.path.join(quality_dir, "joint")
    extract_tif_filename = get_extract_tif_filename(resource.regionName, resource.regionCode)
    source_tif_path = os.path.join(source_joint_dir, extract_tif_filename)
    _validate_tif_file(source_tif_path)

    cache_root = get_standalone_cache_root(config)
    task_cache_dir = get_standalone_task_cache_dir(config, resource.taskId)
    os.makedirs(cache_root, exist_ok=True)

    temp_cache_dir = tempfile.mkdtemp(
        prefix="task.",
        suffix=".tmp",
        dir=cache_root,
    )

    try:
        temp_joint_dir = os.path.join(temp_cache_dir, "joint")
        cached_file = _copy_extract_tif(
            source_joint_dir,
            temp_joint_dir,
            extract_tif_filename,
        )
        cached_tif_path = os.path.join(temp_joint_dir, extract_tif_filename)
        tif_info = _validate_tif_file(cached_tif_path)

        manifest = {
            "version": MANIFEST_VERSION,
            "createdAt": datetime.now().isoformat(timespec="seconds"),
            "taskId": resource.taskId,
            "regionName": resource.regionName,
            "regionCode": resource.regionCode,
            "baseDir": _normalize_base_dir(resource.baseDir),
            "extractTif": {
                "fileName": extract_tif_filename,
                "relativePath": normalize_relative_path(os.path.join("joint", extract_tif_filename)),
                **tif_info,
            },
            "files": [cached_file],
        }
        _write_manifest(os.path.join(temp_cache_dir, MANIFEST_FILENAME), manifest)

        safe_remove_path(task_cache_dir)
        os.replace(temp_cache_dir, task_cache_dir)
        temp_cache_dir = None
        return task_cache_dir
    finally:
        if temp_cache_dir:
            safe_remove_path(temp_cache_dir)


def resolve_standalone_joint_input(resource, config) -> Tuple[Optional[str], str]:
    if not is_standalone_enabled(config):
        return None, "standalone disabled"

    task_cache_dir = get_standalone_task_cache_dir(config, resource.taskId)
    manifest_path = os.path.join(task_cache_dir, MANIFEST_FILENAME)
    if not os.path.isfile(manifest_path):
        return None, f"manifest not found: {manifest_path}"

    try:
        manifest = _read_manifest(manifest_path)
        _validate_manifest_matches_resource(manifest, resource)

        extract_tif = manifest.get("extractTif") or {}
        expected_filename = get_extract_tif_filename(resource.regionName, resource.regionCode)
        if extract_tif.get("fileName") != expected_filename:
            return None, f"manifest tif mismatch: {extract_tif.get('fileName')} != {expected_filename}"

        joint_dir = os.path.join(task_cache_dir, "joint")
        tif_path = os.path.join(joint_dir, expected_filename)
        tif_info = _validate_tif_file(tif_path)
        manifest_size = extract_tif.get("size")
        if manifest_size is not None and manifest_size != tif_info["size"]:
            return None, f"cached tif size mismatch: {tif_info['size']} != {manifest_size}"

        return joint_dir, "cache valid"
    except Exception as exc:
        return None, str(exc)


def _normalize_base_dir(base_dir: str) -> str:
    return normalize_relative_path(base_dir or "").rstrip("/")


def _write_manifest(manifest_path: str, manifest: dict) -> None:
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def _copy_extract_tif(source_joint_dir: str, target_joint_dir: str, tif_filename: str) -> str:
    os.makedirs(target_joint_dir, exist_ok=True)

    source_tif_path = os.path.join(source_joint_dir, tif_filename)
    target_tif_path = os.path.join(target_joint_dir, tif_filename)
    shutil.copy2(source_tif_path, target_tif_path)

    return normalize_relative_path(os.path.join("joint", tif_filename))


def _read_manifest(manifest_path: str) -> dict:
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _validate_manifest_matches_resource(manifest: dict, resource) -> None:
    if manifest.get("version") != MANIFEST_VERSION:
        raise ValueError(f"manifest version mismatch: {manifest.get('version')}")

    checks = {
        "taskId": resource.taskId,
        "regionName": resource.regionName,
        "regionCode": resource.regionCode,
        "baseDir": _normalize_base_dir(resource.baseDir),
    }
    for key, expected_value in checks.items():
        actual_value = manifest.get(key)
        if actual_value != expected_value:
            raise ValueError(f"manifest {key} mismatch: {actual_value} != {expected_value}")


def _validate_tif_file(tif_path: str) -> dict:
    if not os.path.isfile(tif_path):
        raise FileNotFoundError(tif_path)

    size = os.path.getsize(tif_path)
    if size <= 0:
        raise ValueError(f"tif file is empty: {tif_path}")

    dataset = gdal.Open(tif_path)
    if dataset is None:
        raise ValueError(f"tif file is not readable by GDAL: {tif_path}")
    width = dataset.RasterXSize
    height = dataset.RasterYSize
    band_count = dataset.RasterCount
    projection = dataset.GetProjection()
    dataset = None

    if width <= 0 or height <= 0 or band_count <= 0:
        raise ValueError(f"tif file has invalid raster shape: {tif_path}")

    return {
        "size": size,
        "modifiedTime": os.path.getmtime(tif_path),
        "width": width,
        "height": height,
        "bandCount": band_count,
        "hasProjection": bool(projection),
    }
