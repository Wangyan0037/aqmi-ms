"""
Test the post-QT native TIFF delivery path without re-running QT.

This script focuses on the flow after tests/run_qt_extract_flow.py has produced
the native stitched TIFF:

1. Locate the TIFF from tests/output/qt_extract_flow/<taskId>/quality/joint,
   or use --tif-path.
2. Upload it to the delivery MinIO/S3 bucket under joint-native/<taskId>/...
3. POST the same payload shape as delivery.callback to rms /supervisor/aqmi.
4. Poll until rms exposes the dataset or, when --aqmi-tasks-path is provided,
   until the persisted AQMI task reaches done/failed.

Example:
    python tests/test_qt_after.py --case-file tests/qt_extract_cases04.json

Use --reuse-task-id to test with the original case taskId. By default a fresh
taskId is generated so rms cannot skip the download because of an already
prepared local target file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import BotoCoreError, ClientError

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from aqmi.s3 import S3Client, create_s3_client

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback.
    tomllib = None

try:
    import toml
except ModuleNotFoundError:  # pragma: no cover - only needed on Python < 3.11.
    toml = None


DEFAULT_CASE_FILE = os.path.join(PROJECT_ROOT, "tests", "qt_extract_cases04.json")
DEFAULT_LOCAL_OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "tests", "output", "qt_extract_flow")
DEFAULT_RMS_BASE_URL = "http://192.168.110.96:18091"
DEFAULT_POLL_TIMEOUT_SECONDS = 60 * 60
DEFAULT_POLL_INTERVAL_SECONDS = 10
MULTIPART_THRESHOLD_BYTES = 64 * 1024 * 1024
MULTIPART_CHUNK_SIZE_BYTES = 128 * 1024 * 1024
MAX_CONCURRENCY = 4


@dataclass
class CaseBundle:
    cases: List[Dict[str, Any]]


@dataclass
class CallbackTarget:
    task_id: str
    order_id: str
    filename: str
    object_key: str
    tif_path: str
    file_size: int


@dataclass
class DeliveryConfig:
    enabled: bool = False
    endpoint: Optional[str] = None
    access_key: Optional[str] = None
    secret_key: Optional[str] = None
    native_bucket: Optional[str] = None
    callback: Optional[str] = None


def main() -> int:
    args = parse_args()
    bundle = load_case_bundle(args.case_file)
    cases = select_cases(bundle.cases, args.only, include_disabled=args.include_disabled)
    if not cases:
        print("No enabled cases found.", file=sys.stderr)
        return 2

    delivery = get_delivery_config(args)
    configured, reason = is_delivery_configured(delivery)
    if not configured:
        print(f"Delivery config is not usable: {reason}", file=sys.stderr)
        return 2
    args.rms_base_url = args.rms_base_url or derive_rms_base_url(delivery.callback)

    overall_ok = True
    with httpx.Client(timeout=args.http_timeout, follow_redirects=True) as http:
        for index, case in enumerate(cases, start=1):
            name = str(case.get("name") or case.get("taskId") or f"case-{index}")
            print(f"\n[{index}/{len(cases)}] {name}")
            try:
                ok = run_case_after_qt(http, args, case, delivery)
            except Exception as exc:
                ok = False
                print(f"ERROR {name}: {exc}", file=sys.stderr)
            overall_ok = overall_ok and ok
            if not ok and not args.continue_on_error:
                break

    return 0 if overall_ok else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test the post-QT native TIFF upload and /supervisor/aqmi callback flow."
    )
    parser.add_argument("--case-file", default=DEFAULT_CASE_FILE)
    parser.add_argument("--only", action="append", help="Run only matching case name or original taskId.")
    parser.add_argument("--include-disabled", action="store_true")
    parser.add_argument("--continue-on-error", action="store_true")

    parser.add_argument("--tif-path", help="Use this native TIFF instead of resolving from local output.")
    parser.add_argument("--local-output-root", default=DEFAULT_LOCAL_OUTPUT_ROOT)
    parser.add_argument("--reuse-task-id", action="store_true", help="Use the original case taskId.")
    parser.add_argument("--task-id", help="Override the taskId sent to rms.")
    parser.add_argument("--task-id-suffix", help="Suffix used when generating a fresh taskId.")
    parser.add_argument("--object-key", help="Override the delivery object key.")
    parser.add_argument("--skip-upload", action="store_true", help="Assume object already exists in delivery bucket.")

    parser.add_argument("--callback-url", help="Override delivery.callback.")
    parser.add_argument("--rms-base-url", help="Defaults to delivery.callback base URL.")
    parser.add_argument("--aqmi-tasks-path", help="Optional rms aqmi_tasks.json for exact done/failed polling.")
    parser.add_argument("--no-poll", action="store_true", help="Only upload and POST callback.")
    parser.add_argument("--poll-timeout", type=float, default=DEFAULT_POLL_TIMEOUT_SECONDS)
    parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL_SECONDS)
    parser.add_argument("--http-timeout", type=float, default=120.0)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def load_case_bundle(case_file: str) -> CaseBundle:
    with open(case_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        data = data.get("cases", [])

    if not isinstance(data, list):
        raise ValueError("case file must be a JSON list or an object with a 'cases' list")

    return CaseBundle(cases=data)


def select_cases(
    cases: Iterable[Dict[str, Any]],
    only: Optional[List[str]],
    *,
    include_disabled: bool,
) -> List[Dict[str, Any]]:
    selected: List[Dict[str, Any]] = []
    only_set = set(only or [])
    for case in cases:
        if not include_disabled and case.get("enabled") is False:
            continue

        case_names = {str(case.get("name") or ""), str(case.get("taskId") or "")}
        if only_set and case_names.isdisjoint(only_set):
            continue

        selected.append(case)
    return selected


def get_delivery_config(args: argparse.Namespace) -> DeliveryConfig:
    delivery = load_delivery_config(os.path.join(PROJECT_ROOT, "config.toml"))
    if args.callback_url:
        delivery.callback = args.callback_url
    return delivery


def load_delivery_config(config_path: str) -> DeliveryConfig:
    if not os.path.isfile(config_path):
        return DeliveryConfig()

    with open(config_path, "rb") as f:
        if tomllib is not None:
            data = tomllib.load(f)
        elif toml is not None:
            data = toml.loads(f.read().decode("utf-8"))
        else:
            raise RuntimeError("Python < 3.11 requires the 'toml' package to read config.toml")

    delivery = data.get("delivery") or {}
    return DeliveryConfig(
        enabled=bool(delivery.get("enabled", False)),
        endpoint=delivery.get("endpoint"),
        access_key=delivery.get("accessKey"),
        secret_key=delivery.get("secretKey"),
        native_bucket=delivery.get("nativeBucket"),
        callback=delivery.get("callback"),
    )


def is_delivery_configured(delivery: DeliveryConfig) -> tuple[bool, str]:
    if not delivery.enabled:
        return False, "delivery disabled"
    missing = [
        name
        for name, value in {
            "endpoint": delivery.endpoint,
            "accessKey": delivery.access_key,
            "secretKey": delivery.secret_key,
            "nativeBucket": delivery.native_bucket,
            "callback": delivery.callback,
        }.items()
        if not value
    ]
    if missing:
        return False, f"missing delivery fields: {', '.join(missing)}"
    return True, "configured"


def derive_rms_base_url(callback_url: Optional[str]) -> str:
    if not callback_url:
        return DEFAULT_RMS_BASE_URL
    parts = urlsplit(callback_url)
    if not parts.scheme or not parts.netloc:
        return DEFAULT_RMS_BASE_URL
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def run_case_after_qt(
    http: httpx.Client,
    args: argparse.Namespace,
    case: Dict[str, Any],
    delivery: DeliveryConfig,
) -> bool:
    target = build_callback_target(args, case)
    payload = build_callback_payload(case, delivery, target)

    print(f"original taskId: {require_field(case, 'taskId')}")
    print(f"effective taskId: {target.task_id}")
    print(f"tif: {target.tif_path}")
    print(f"size: {target.file_size}")
    print(f"s3: s3://{delivery.native_bucket}/{target.object_key}")
    print(f"callback: {delivery.callback}")
    print(f"rms base: {args.rms_base_url}")
    if args.aqmi_tasks_path:
        if os.path.isfile(args.aqmi_tasks_path):
            print(f"aqmi task store: {args.aqmi_tasks_path}")
        else:
            print(f"aqmi task store not found, falling back to /datasets: {args.aqmi_tasks_path}")

    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True

    if not args.skip_upload:
        upload_native_tif(delivery, target)
    verify_object_size(delivery, target)

    response = post_callback(http, delivery.callback, payload)
    if not response.is_success:
        return False
    if args.no_poll:
        print("callback accepted; polling skipped by --no-poll")
        return True

    return poll_rms_until_ready(http, args, target.task_id)


def build_callback_target(args: argparse.Namespace, case: Dict[str, Any]) -> CallbackTarget:
    original_task_id = str(require_field(case, "taskId")).strip()
    if args.task_id:
        task_id = args.task_id.strip()
    elif args.reuse_task_id:
        task_id = original_task_id
    else:
        suffix = args.task_id_suffix or datetime.now().strftime("after-%Y%m%d%H%M%S")
        task_id = f"{original_task_id}-{suffix}"

    tif_path = args.tif_path or resolve_native_tif_path(case, args.local_output_root)
    if not os.path.isfile(tif_path):
        raise FileNotFoundError(f"native TIFF not found: {tif_path}")

    filename = os.path.basename(tif_path)
    file_size = os.path.getsize(tif_path)
    if file_size <= 0:
        raise ValueError(f"native TIFF is empty: {tif_path}")

    object_key = args.object_key or f"joint-native/{task_id}/{filename}"
    order_id = str(case.get("orderId") or f"order-{task_id}").strip()
    if task_id != original_task_id and not args.task_id:
        order_id = f"{order_id}-{task_id.rsplit('-', 1)[-1]}"

    return CallbackTarget(
        task_id=task_id,
        order_id=order_id,
        filename=filename,
        object_key=object_key.replace("\\", "/"),
        tif_path=tif_path,
        file_size=file_size,
    )


def resolve_native_tif_path(case: Dict[str, Any], local_output_root: str) -> str:
    original_task_id = str(require_field(case, "taskId")).strip()
    quality_dir = os.path.join(local_output_root, original_task_id, "quality")
    expected = os.path.join(quality_dir, "joint", native_tif_filename(case))
    if os.path.isfile(expected):
        return expected

    joint_dir = os.path.join(quality_dir, "joint")
    if not os.path.isdir(joint_dir):
        raise FileNotFoundError(f"quality joint dir not found: {joint_dir}")

    candidates = [
        os.path.join(joint_dir, name)
        for name in os.listdir(joint_dir)
        if name.lower().endswith((".tif", ".tiff"))
    ]
    if not candidates:
        raise FileNotFoundError(f"no TIFF found in {joint_dir}")

    non_extract = [path for path in candidates if "_extract" not in os.path.basename(path).lower()]
    return max(non_extract or candidates, key=os.path.getsize)


def build_callback_payload(
    case: Dict[str, Any],
    delivery: DeliveryConfig,
    target: CallbackTarget,
) -> Dict[str, Any]:
    return {
        "taskId": target.task_id,
        "taskName": str(case.get("taskName") or ""),
        "orderId": target.order_id,
        "regionName": str(require_field(case, "regionName")),
        "regionCode": str(require_field(case, "regionCode")),
        "filename": target.filename,
        "fileSize": target.file_size,
        "oss": {
            "endpoint": delivery.endpoint,
            "accessKey": delivery.access_key,
            "secretKey": delivery.secret_key,
            "bucketName": delivery.native_bucket,
            "objectKey": target.object_key,
        },
    }


def upload_native_tif(delivery: DeliveryConfig, target: CallbackTarget) -> None:
    print("uploading native TIFF...")
    transfer_settings = TransferConfig(
        multipart_threshold=MULTIPART_THRESHOLD_BYTES,
        multipart_chunksize=MULTIPART_CHUNK_SIZE_BYTES,
        max_concurrency=MAX_CONCURRENCY,
        use_threads=True,
    )
    client = S3Client(
        endpoint_url=delivery.endpoint,
        access_key=delivery.access_key,
        secret_key=delivery.secret_key,
        bucket_name=delivery.native_bucket,
    )
    started = time.monotonic()
    client.upload_file(
        target.tif_path,
        target.object_key,
        extra_args={"ContentType": "image/tiff"},
        transfer_config=transfer_settings,
    )
    elapsed = time.monotonic() - started
    print(f"upload done in {elapsed:.1f}s")


def verify_object_size(delivery: DeliveryConfig, target: CallbackTarget) -> None:
    client = create_s3_client(delivery.endpoint, delivery.access_key, delivery.secret_key)
    try:
        response = client.head_object(Bucket=delivery.native_bucket, Key=target.object_key)
        actual_size = int(response["ContentLength"])
    except (BotoCoreError, ClientError) as exc:
        raise RuntimeError(f"delivery object is not readable: {exc}") from exc
    finally:
        client.close()

    if actual_size != target.file_size:
        raise RuntimeError(f"delivery object size mismatch: expected={target.file_size}, actual={actual_size}")
    print("object head ok")


def post_callback(
    http: httpx.Client,
    callback_url: str,
    payload: Dict[str, Any],
) -> httpx.Response:
    print("posting /supervisor/aqmi callback...")
    response = http.post(callback_url, json=payload)
    print(f"callback status={response.status_code}")
    try:
        print(json.dumps(response.json(), ensure_ascii=False, indent=2))
    except ValueError:
        print(response.text)
    return response


def native_tif_filename(case: Dict[str, Any]) -> str:
    region_name = str(require_field(case, "regionName"))
    region_name = region_name.replace("\\", "/").rsplit("/", 1)[-1]
    return f"{region_name}_{require_field(case, 'regionCode')}.tif"


def poll_rms_until_ready(
    http: httpx.Client,
    args: argparse.Namespace,
    task_id: str,
) -> bool:
    deadline = time.monotonic() + args.poll_timeout
    last_seen = ""
    while time.monotonic() < deadline:
        status = read_aqmi_task_status(args.aqmi_tasks_path, task_id) if args.aqmi_tasks_path else None
        if status:
            marker = json.dumps(status, ensure_ascii=False, sort_keys=True)
            if marker != last_seen:
                last_seen = marker
                print(f"aqmi task: {marker}")
            if status.get("status") == "done":
                print("AQMI prepare done.")
                return True
            if status.get("status") == "failed":
                print("AQMI prepare failed.", file=sys.stderr)
                return False

        dataset = find_dataset(http, args.rms_base_url, task_id)
        if dataset:
            print("dataset is visible in rms /datasets")
            print(json.dumps(dataset, ensure_ascii=False, indent=2))
            return True

        time.sleep(args.poll_interval)

    print(f"Timed out waiting for rms after {args.poll_timeout:.0f}s", file=sys.stderr)
    return False


def read_aqmi_task_status(path: Optional[str], task_id: str) -> Optional[Dict[str, Any]]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            store = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "unknown", "lastError": f"read aqmi_tasks.json failed: {exc}"}

    for task in store.get("tasks", []):
        if task.get("task_id") == task_id or task.get("taskId") == task_id:
            return {
                "status": first_present(task, "status"),
                "attempts": first_present(task, "attempts"),
                "downloadedBytes": first_present(task, "downloaded_bytes", "downloadedBytes"),
                "totalBytes": first_present(task, "total_bytes", "totalBytes"),
                "lastError": first_present(task, "last_error", "lastError"),
                "lastErrorRetryable": first_present(task, "last_error_retryable", "lastErrorRetryable"),
                "targetPath": first_present(task, "target_path", "targetPath"),
            }
    return None


def first_present(data: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data:
            return data[key]
    return None


def find_dataset(http: httpx.Client, rms_base_url: str, task_id: str) -> Optional[Dict[str, Any]]:
    url = f"{rms_base_url.rstrip('/')}/datasets"
    try:
        response = http.get(url)
        if not response.is_success:
            return None
        datasets = response.json()
    except (httpx.HTTPError, ValueError):
        return None

    if not isinstance(datasets, list):
        return None
    for dataset in datasets:
        dataset_id = ((dataset.get("dataset") or {}).get("id") if isinstance(dataset, dict) else None)
        if dataset_id == task_id:
            return dataset
    return None


def require_field(case: Dict[str, Any], field_name: str) -> Any:
    value = case.get(field_name)
    if value is None or value == "":
        raise ValueError(f"missing required field '{field_name}' for case {case.get('name') or case.get('taskId')}")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
