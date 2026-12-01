import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import httpx
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import BotoCoreError, ClientError

from aqmi.config import Config, Delivery
from aqmi.log import get_logger
from aqmi.s3 import S3Client
from aqmi.utils.common import safe_remove_path
from aqmi.utils.text import split_fetch


logger = get_logger(__name__)

MULTIPART_THRESHOLD_BYTES = 64 * 1024 * 1024
MULTIPART_CHUNK_SIZE_BYTES = 128 * 1024 * 1024
MAX_CONCURRENCY = 4


@dataclass
class PreparedDelivery:
    task_root: str
    task_dir: str
    staged_tif_path: str
    manifest_path: str
    active_file_path: str
    lock_file_path: str
    metadata: dict[str, Any]
    native_object_key: str
    staging_mode: str


@dataclass
class DeliveryResult:
    success: bool
    message: str
    skipped: bool = False
    task_dir: Optional[str] = None
    native_bucket: Optional[str] = None
    native_object_key: Optional[str] = None
    manifest_path: Optional[str] = None
    pid: Optional[int] = None


def _normalize_task_id(task_id: Optional[str]) -> str:
    value = str(task_id).strip() if task_id is not None else ""
    return value or "unknown_task"


def _default_delivery_root() -> str:
    config = Config.get_config()
    return os.path.join(config.tmp_path, "delivery")


def get_native_tif_relative_path(region_name: Optional[str], region_code: Optional[str]) -> str:
    file_name = f"{split_fetch(region_name, '/', True)}_{region_code}.tif"
    return f"joint/{file_name}"


def get_native_tif_local_path(quality_dir: str, region_name: Optional[str], region_code: Optional[str]) -> str:
    return os.path.join(quality_dir, get_native_tif_relative_path(region_name, region_code))


def _get_delivery_config() -> Optional[Delivery]:
    config = Config.get_config()
    return config.delivery


def is_delivery_configured(delivery_config: Optional[Delivery] = None) -> tuple[bool, str]:
    current_config = delivery_config or _get_delivery_config()
    return _is_configured(current_config)


def _is_configured(delivery_config: Optional[Delivery]) -> tuple[bool, str]:
    if delivery_config is None:
        return False, "delivery 配置不存在"

    if not delivery_config.enabled:
        return False, "delivery 未启用"

    required_fields = {
        "endpoint": delivery_config.endpoint,
        "accessKey": delivery_config.accessKey,
        "secretKey": delivery_config.secretKey,
        "nativeBucket": delivery_config.nativeBucket,
        "callback": delivery_config.callback,
    }
    missing_fields = [name for name, value in required_fields.items() if not value]
    if missing_fields:
        return False, f"delivery 配置缺失: {', '.join(missing_fields)}"

    return True, "configured"


def _build_run_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return f"{timestamp}_{os.getpid()}"


def _is_pid_running(pid: Optional[int]) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _release_delivery_lock(lock_file_path: str, active_file_path: str) -> None:
    for path in (active_file_path, lock_file_path):
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            continue


def _cleanup_task_root_if_empty(task_root: str) -> None:
    try:
        if os.path.isdir(task_root) and not os.listdir(task_root):
            os.rmdir(task_root)
    except OSError:
        pass


def _cleanup_delivery_task(
    task_dir: str,
    lock_file_path: Optional[str] = None,
    active_file_path: Optional[str] = None,
    task_root: Optional[str] = None,
) -> None:
    if lock_file_path and active_file_path:
        _release_delivery_lock(lock_file_path, active_file_path)

    safe_remove_path(task_dir)
    _cleanup_task_root_if_empty(task_root or os.path.dirname(task_dir))


def _acquire_delivery_lock(task_root: str) -> tuple[bool, str, str, str]:
    os.makedirs(task_root, exist_ok=True)
    lock_file_path = os.path.join(task_root, "active.lock")
    active_file_path = os.path.join(task_root, "active.json")

    for _ in range(2):
        try:
            fd = os.open(lock_file_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return True, "", lock_file_path, active_file_path
        except FileExistsError:
            if os.path.isfile(active_file_path):
                try:
                    with open(active_file_path, "r", encoding="utf-8") as f:
                        active_payload = json.load(f)
                except (OSError, json.JSONDecodeError):
                    active_payload = {}
                active_pid = active_payload.get("pid")
                if _is_pid_running(active_pid):
                    return False, f"taskId={active_payload.get('taskId')} 的 delivery 仍在进行中", lock_file_path, active_file_path

                stale_task_dir = active_payload.get("taskDir")
                if stale_task_dir and os.path.isdir(stale_task_dir):
                    safe_remove_path(stale_task_dir)

            _release_delivery_lock(lock_file_path, active_file_path)

    return False, "delivery 锁获取失败", lock_file_path, active_file_path


def _ensure_file(path: str, label: str) -> None:
    if not path:
        raise ValueError(f"{label} is required")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{label} not found: {path}")


def _create_s3_client(delivery_config: Delivery) -> S3Client:
    return S3Client(
        endpoint_url=delivery_config.endpoint,
        access_key=delivery_config.accessKey,
        secret_key=delivery_config.secretKey,
        bucket_name=delivery_config.nativeBucket,
    )


def _build_manifest(
    tif_path: str,
    task_id: Optional[str],
    task_name: Optional[str],
    order_id: Optional[str],
    region_name: Optional[str],
    region_code: Optional[str],
    native_bucket: str,
    native_object_key: str,
    extra_metadata: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    oss_metadata = {
        "bucketName": native_bucket,
        "objectKey": native_object_key,
    }
    metadata = {
        "taskId": task_id,
        "taskName": task_name,
        "orderId": order_id,
        "regionName": region_name,
        "regionCode": region_code,
        "filename": os.path.basename(tif_path),
        "fileSize": os.path.getsize(tif_path),
        "createdAt": datetime.now().astimezone().isoformat(),
        "oss": oss_metadata,
    }
    if extra_metadata:
        metadata.update(extra_metadata)
        metadata["oss"] = {
            **(extra_metadata.get("oss") or {}),
            **oss_metadata,
        }
    return metadata


def _load_manifest(manifest_path: str) -> dict[str, Any]:
    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _log_delivery_failure(message: str, metadata: Optional[dict[str, Any]] = None) -> None:
    task_id = metadata.get("taskId") if metadata else None
    filename = metadata.get("filename") if metadata else None
    logger.error(
        "原始影像投递失败"
        + (f" taskId={task_id}" if task_id else "")
        + (f" filename={filename}" if filename else "")
        + f": {message}"
    )


def _post_delivery_callback(callback_url: str, payload: dict[str, Any]) -> httpx.Response:
    return httpx.post(callback_url, json=payload, timeout=60.0)


def _build_callback_payload(
    metadata: dict[str, Any],
    delivery_config: Delivery,
) -> dict[str, Any]:
    metadata_oss = metadata.get("oss") or {}
    oss_payload = {
        "endpoint": delivery_config.endpoint,
        "accessKey": delivery_config.accessKey,
        "secretKey": delivery_config.secretKey,
        "bucketName": metadata_oss.get("bucketName"),
        "objectKey": metadata_oss.get("objectKey"),
    }
    return {
        "taskId": metadata.get("taskId"),
        "taskName": metadata.get("taskName"),
        "orderId": metadata.get("orderId"),
        "regionName": metadata.get("regionName"),
        "regionCode": metadata.get("regionCode"),
        "filename": metadata.get("filename"),
        "fileSize": metadata.get("fileSize"),
        "oss": oss_payload,
    }


def _stage_tif_for_delivery(source_tif_path: str, staged_tif_path: str) -> str:
    if os.path.exists(staged_tif_path):
        safe_remove_path(staged_tif_path)

    parent_dir = os.path.dirname(staged_tif_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    try:
        os.link(source_tif_path, staged_tif_path)
        return "hardlink"
    except OSError:
        shutil.copy2(source_tif_path, staged_tif_path)
        return "copied"


def prepare_delivery(
    tif_path: str,
    task_id: Optional[str],
    task_name: Optional[str] = None,
    order_id: Optional[str] = None,
    region_name: Optional[str] = None,
    region_code: Optional[str] = None,
    delivery_root: Optional[str] = None,
    extra_metadata: Optional[dict[str, Any]] = None,
    delivery_config: Optional[Delivery] = None,
) -> PreparedDelivery:
    _ensure_file(tif_path, "tif_path")

    current_config = delivery_config or _get_delivery_config()
    configured, reason = _is_configured(current_config)
    if not configured:
        raise RuntimeError(reason)

    task_key = _normalize_task_id(task_id)
    delivery_base = delivery_root or _default_delivery_root()
    task_root = os.path.join(delivery_base, task_key)
    acquired, reason, lock_file_path, active_file_path = _acquire_delivery_lock(task_root)
    if not acquired:
        raise RuntimeError(reason)

    run_id = _build_run_id()
    task_dir = os.path.join(task_root, run_id)

    try:
        os.makedirs(task_dir, exist_ok=True)

        file_name = os.path.basename(tif_path)
        staged_tif_path = os.path.join(task_dir, file_name)
        # manifest.json 仅作为本地投递子进程的元数据文件，不上传到对象存储。
        manifest_path = os.path.join(task_dir, "manifest.json")

        staging_mode = _stage_tif_for_delivery(tif_path, staged_tif_path)

        native_object_key = f"joint-native/{task_key}/{file_name}"
        metadata = _build_manifest(
            tif_path=staged_tif_path,
            task_id=task_id,
            task_name=task_name,
            order_id=order_id,
            region_name=region_name,
            region_code=region_code,
            native_bucket=current_config.nativeBucket,
            native_object_key=native_object_key,
            extra_metadata=extra_metadata,
        )

        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)
    except Exception:
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        raise

    return PreparedDelivery(
        task_root=task_root,
        task_dir=task_dir,
        staged_tif_path=staged_tif_path,
        manifest_path=manifest_path,
        active_file_path=active_file_path,
        lock_file_path=lock_file_path,
        metadata=metadata,
        native_object_key=native_object_key,
        staging_mode=staging_mode,
    )


def _spawn_creationflags() -> int:
    if os.name != "nt":
        return 0
    detached_process = getattr(subprocess, "DETACHED_PROCESS", 0)
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return detached_process | create_no_window


def dispatch_delivery(
    tif_path: str,
    task_id: Optional[str],
    task_name: Optional[str] = None,
    order_id: Optional[str] = None,
    region_name: Optional[str] = None,
    region_code: Optional[str] = None,
    delivery_root: Optional[str] = None,
    extra_metadata: Optional[dict[str, Any]] = None,
    delivery_config: Optional[Delivery] = None,
) -> DeliveryResult:
    current_config = delivery_config or _get_delivery_config()
    configured, reason = _is_configured(current_config)
    if not configured:
        return DeliveryResult(success=False, skipped=True, message=reason)

    try:
        prepared = prepare_delivery(
            tif_path=tif_path,
            task_id=task_id,
            task_name=task_name,
            order_id=order_id,
            region_name=region_name,
            region_code=region_code,
            delivery_root=delivery_root,
            extra_metadata=extra_metadata,
            delivery_config=current_config,
        )
    except Exception as exc:
        return DeliveryResult(success=False, message=str(exc))

    command = [
        sys.executable,
        "-m",
        "aqmi.utils.delivery",
        "--task-dir",
        prepared.task_dir,
    ]

    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=_spawn_creationflags(),
            close_fds=(os.name != "nt"),
        )
    except OSError as exc:
        _cleanup_delivery_task(
            prepared.task_dir,
            lock_file_path=prepared.lock_file_path,
            active_file_path=prepared.active_file_path,
            task_root=prepared.task_root,
        )
        return DeliveryResult(
            success=False,
            message=f"启动 delivery 子进程失败: {exc}",
            task_dir=prepared.task_dir,
            native_bucket=current_config.nativeBucket,
            native_object_key=prepared.native_object_key,
            manifest_path=prepared.manifest_path,
        )

    active_payload = {
        "pid": process.pid,
        "taskId": task_id,
        "taskDir": prepared.task_dir,
        "taskRoot": prepared.task_root,
        "stagingMode": prepared.staging_mode,
        "nativeObjectKey": prepared.native_object_key,
        "startedAt": datetime.now().astimezone().isoformat(),
    }
    try:
        with open(prepared.active_file_path, "w", encoding="utf-8") as f:
            json.dump(active_payload, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        try:
            process.terminate()
        except OSError:
            pass
        _cleanup_delivery_task(
            prepared.task_dir,
            lock_file_path=prepared.lock_file_path,
            active_file_path=prepared.active_file_path,
            task_root=prepared.task_root,
        )
        return DeliveryResult(
            success=False,
            message=f"写入 delivery 活动状态失败: {exc}",
            task_dir=prepared.task_dir,
            native_bucket=current_config.nativeBucket,
            native_object_key=prepared.native_object_key,
            manifest_path=prepared.manifest_path,
        )

    return DeliveryResult(
        success=True,
        message="delivery 任务已启动",
        task_dir=prepared.task_dir,
        native_bucket=current_config.nativeBucket,
        native_object_key=prepared.native_object_key,
        manifest_path=prepared.manifest_path,
        pid=process.pid,
    )


def run_delivery_worker(task_dir: str, delivery_config: Optional[Delivery] = None) -> DeliveryResult:
    task_root = os.path.dirname(task_dir)
    active_file_path = os.path.join(task_root, "active.json")
    lock_file_path = os.path.join(task_root, "active.lock")
    manifest_path = os.path.join(task_dir, "manifest.json")

    if not os.path.isfile(manifest_path):
        message = f"delivery manifest not found: {manifest_path}"
        _log_delivery_failure(message)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(success=False, message=message, task_dir=task_dir)

    try:
        metadata = _load_manifest(manifest_path)
    except (OSError, json.JSONDecodeError) as exc:
        message = f"delivery manifest read failed: {exc}"
        _log_delivery_failure(message)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(success=False, message=message, task_dir=task_dir)

    task_id = metadata.get("taskId")
    filename = metadata.get("filename")
    file_size = metadata.get("fileSize")
    native_object_key = metadata.get("oss", {}).get("objectKey")
    staged_tif_path = os.path.join(task_dir, filename) if filename else ""

    current_config = delivery_config or _get_delivery_config()
    configured, reason = _is_configured(current_config)
    if not configured:
        _log_delivery_failure(reason, metadata)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(success=False, message=reason, task_dir=task_dir)

    if not os.path.isfile(staged_tif_path):
        message = f"delivery staged tif not found: {staged_tif_path}"
        _log_delivery_failure(message, metadata)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(success=False, message=message, task_dir=task_dir)

    if not native_object_key:
        message = "delivery object key is empty"
        _log_delivery_failure(message, metadata)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(success=False, message=message, task_dir=task_dir)

    transfer_settings = TransferConfig(
        multipart_threshold=MULTIPART_THRESHOLD_BYTES,
        multipart_chunksize=MULTIPART_CHUNK_SIZE_BYTES,
        max_concurrency=MAX_CONCURRENCY,
        use_threads=True,
    )

    client = None
    try:
        upload_started_at = datetime.now().astimezone()
        client = _create_s3_client(current_config)
        client.upload_file(
            staged_tif_path,
            native_object_key,
            extra_args={"ContentType": "image/tiff"},
            transfer_config=transfer_settings,
        )
    except (OSError, BotoCoreError, ClientError) as exc:
        message = f"上传失败: {exc}"
        _log_delivery_failure(message, metadata)
        _cleanup_delivery_task(
            task_dir,
            lock_file_path=lock_file_path,
            active_file_path=active_file_path,
            task_root=task_root,
        )
        return DeliveryResult(
            success=False,
            message=message,
            task_dir=task_dir,
            native_bucket=current_config.nativeBucket,
            native_object_key=native_object_key,
            manifest_path=manifest_path,
        )
    finally:
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    upload_ended_at = datetime.now().astimezone()
    callback_payload = _build_callback_payload(
        metadata,
        current_config,
    )

    callback_success = False
    callback_message = "上传完成"
    try:
        callback_response = _post_delivery_callback(current_config.callback, callback_payload)
        if callback_response.is_success:
            callback_success = True
            logger.info(
                "原始影像投递成功并已回调: "
                f"taskId={task_id}, filename={filename}, size={file_size}, "
                f"start={upload_started_at.isoformat()}, end={upload_ended_at.isoformat()}"
            )
        else:
            response_text = callback_response.text.strip()
            callback_message = f"上传成功但回调失败: status={callback_response.status_code}, reason={response_text}"
            logger.error(
                "原始影像投递回调失败: "
                f"taskId={task_id}, status={callback_response.status_code}, reason={response_text}"
            )
    except httpx.HTTPError as exc:
        callback_message = f"上传成功但回调异常: {exc}"
        logger.error(f"原始影像投递回调异常: taskId={task_id}, error={exc}")

    _cleanup_delivery_task(
        task_dir,
        lock_file_path=lock_file_path,
        active_file_path=active_file_path,
        task_root=task_root,
    )
    return DeliveryResult(
        success=callback_success,
        message=callback_message,
        task_dir=task_dir,
        native_bucket=current_config.nativeBucket,
        native_object_key=native_object_key,
        manifest_path=manifest_path,
    )


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run native TIFF delivery worker.")
    parser.add_argument("--task-dir", required=True)
    return parser


def main() -> int:
    args = build_argument_parser().parse_args()
    result = run_delivery_worker(args.task_dir)
    if result.success:
        logger.info(result.message)
        return 0
    logger.warning(result.message)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
