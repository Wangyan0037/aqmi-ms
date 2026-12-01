"""
Run /qt and /extract sequentially for one or more local integration cases.

Usage:
    uv run python tests/run_qt_extract_flow.py --base-url http://192.168.110.96:1089
    uv run python tests/run_qt_extract_flow.py --case-file tests/qt_extract_cases.json

Fill COMMON_OSS and TEST_CASES below for quick local batches, or provide a JSON
case file with the same fields. JSON files may also contain a top-level "oss" or
"commonOss" object shared by all cases. This script calls a running AQMI server;
it does not start the server itself.

When a case contains "localImageDir", the default flow uploads that local folder
to "imageDir" before calling /qt. If "imageDir" is omitted, it defaults to
"{baseDir}/images".

For quick same-machine testing without uploading input photos or extract results,
use --local-qt or set case "localQt": true. The script will run the QT pipeline
directly from localImageDir, dispatch native TIFF delivery when configured, write
standalone_cache/<taskId>, and run extract locally from that cache.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

import httpx

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from aqmi.s3 import S3Client


DEFAULT_BASE_URL = "http://192.168.110.96:1089"
DEFAULT_LOCAL_OUTPUT_ROOT = os.path.join(PROJECT_ROOT, "tests", "output", "qt_extract_flow")


# Fill this once for the S3/OSS used by all local test cases. Case-level "oss"
# values override these fields when needed.
COMMON_OSS: Dict[str, Any] = {
    "ossCode": "minio",
    "endpoint": "http://127.0.0.1:9000",
    "accessKey": "admin",
    "secretKey": "password",
    "bucketName": "aqmi",
}


# Add local test cases here. Keep "enabled": False for examples that should not
# run by default.
TEST_CASES: List[Dict[str, Any]] = [
    {
        "enabled": False,
        "name": "example-region",
        "taskId": "example-task-id",
        "taskName": "example-task-name",
        "orderId": "example-order-id",
        "regionName": "示例镇",
        "regionCode": "420704100",
        "baseDir": "example/base/dir",
        # Local folder to upload before /qt. If imageDir is omitted, the script
        # uses "{baseDir}/images" as the upload destination.
        "localImageDir": "E:/path/to/local/photos",
        # Optional: run QT locally, prepare standalone cache, then call /extract.
        # Requires config.toml [standalone].enabled = true in the running server.
        "localQt": False,
        "imageDir": "example/base/dir/images",
        # Optional: override COMMON_OSS per case.
        # "oss": {...},
    },
]


@dataclass
class FlowResult:
    case_name: str
    qt_status: Optional[int | str] = None
    extract_status: Optional[int | str] = None
    ok: bool = False


@dataclass
class CaseBundle:
    cases: List[Dict[str, Any]]
    common_oss: Dict[str, Any]


def main() -> int:
    args = parse_args()
    bundle = load_case_bundle(args.case_file)
    cases = select_cases(bundle.cases, args.only, include_disabled=args.include_disabled)

    if not cases:
        print("No enabled cases found. Fill TEST_CASES or pass --case-file.", file=sys.stderr)
        return 2

    print(f"Base URL: {args.base_url.rstrip('/')}")
    print(f"Cases: {len(cases)}")
    if args.dry_run:
        for case in cases:
            print(json.dumps(build_qt_payload(case, bundle.common_oss), ensure_ascii=False, indent=2))
            print(json.dumps(build_extract_payload(case, bundle.common_oss), ensure_ascii=False, indent=2))
        return 0

    results: List[FlowResult] = []
    with httpx.Client(timeout=args.timeout, follow_redirects=True) as client:
        for index, case in enumerate(cases, start=1):
            case_name = str(case.get("name") or case.get("taskId") or f"case-{index}")
            print(f"\n[{index}/{len(cases)}] {case_name}")

            try:
                result = run_case(client, args, case, case_name, bundle.common_oss)
                results.append(result)
                if not result.ok and not args.continue_on_error:
                    break
            except Exception as exc:
                print(f"ERROR {case_name}: {exc}", file=sys.stderr)
                results.append(FlowResult(case_name=case_name, ok=False))
                if not args.continue_on_error:
                    break

    print_summary(results)
    return 0 if results and all(result.ok for result in results) else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run /qt then /extract for AQMI integration cases.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="AQMI server base URL.")
    parser.add_argument("--case-file", help="JSON file containing a list of cases or {'cases': [...]} .")
    parser.add_argument("--only", action="append", help="Run only cases whose name or taskId matches. Repeatable.")
    parser.add_argument("--include-disabled", action="store_true", help="Run cases even when enabled=false.")
    parser.add_argument("--skip-qt", action="store_true", help="Skip /qt and call only /extract.")
    parser.add_argument("--skip-extract", action="store_true", help="Skip /extract and call only /qt.")
    parser.add_argument("--local-qt", action="store_true", help="Run QT and extract locally from localImageDir without OSS input/output upload.")
    parser.add_argument("--remote-extract", action="store_true", help="With --local-qt, still call /extract instead of local extract.")
    parser.add_argument("--local-output-root", default=DEFAULT_LOCAL_OUTPUT_ROOT, help="Working root for --local-qt.")
    parser.add_argument("--keep-local-work", action="store_true", help="Keep QT quality output, extract output, and standalone cache for inspection.")
    parser.add_argument("--keep-local-quality", action="store_true", help="Keep local QT quality output after standalone cache is prepared.")
    parser.add_argument("--keep-standalone-cache", action="store_true", help="Keep standalone_cache/<taskId> after local extract.")
    parser.add_argument("--skip-delivery", action="store_true", help="Skip native TIFF delivery in --local-qt mode.")
    parser.add_argument("--skip-upload", action="store_true", help="Do not upload localImageDir before /qt.")
    parser.add_argument("--continue-on-error", action="store_true", help="Continue running later cases after a failure.")
    parser.add_argument("--delay-seconds", type=float, default=0.0, help="Delay between /qt and /extract.")
    parser.add_argument("--timeout", type=float, default=21600.0, help="HTTP timeout seconds for each request.")
    parser.add_argument("--dry-run", action="store_true", help="Print request payloads without calling the server.")
    return parser.parse_args()


def load_case_bundle(case_file: Optional[str]) -> CaseBundle:
    if not case_file:
        return CaseBundle(cases=copy.deepcopy(TEST_CASES), common_oss=copy.deepcopy(COMMON_OSS))

    with open(case_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    common_oss = copy.deepcopy(COMMON_OSS)
    if isinstance(data, dict):
        common_oss.update(data.get("oss") or data.get("commonOss") or {})
        data = data.get("cases", [])

    if not isinstance(data, list):
        raise ValueError("case file must be a JSON list or an object with a 'cases' list")

    return CaseBundle(cases=data, common_oss=common_oss)


def select_cases(
    cases: Iterable[Dict[str, Any]],
    only: Optional[List[str]],
    include_disabled: bool,
) -> List[Dict[str, Any]]:
    selected = []
    only_set = set(only or [])
    for case in cases:
        if not include_disabled and case.get("enabled") is False:
            continue

        case_names = {str(case.get("name") or ""), str(case.get("taskId") or "")}
        if only_set and case_names.isdisjoint(only_set):
            continue

        selected.append(case)

    return selected


def run_case(
    client: httpx.Client,
    args: argparse.Namespace,
    case: Dict[str, Any],
    case_name: str,
    common_oss: Dict[str, Any],
) -> FlowResult:
    result = FlowResult(case_name=case_name)
    local_qt = is_local_qt_enabled(args, case)
    local_extract = local_qt and not args.remote_extract

    if not args.skip_qt and local_qt:
        run_local_qt(case, common_oss, args)
        result.qt_status = "local"
    elif not args.skip_qt:
        if not args.skip_upload:
            upload_local_images_if_needed(case, common_oss)
        qt_payload = build_qt_payload(case, common_oss)
        result.qt_status = post_json(client, args.base_url, "/qt/", qt_payload, "qt")
        if result.qt_status >= 400:
            result.ok = False
            return result

    if args.delay_seconds > 0 and not args.skip_qt and not args.skip_extract:
        time.sleep(args.delay_seconds)

    if not args.skip_extract and local_extract:
        run_local_extract(case, common_oss, args)
        result.extract_status = "local"
    elif not args.skip_extract:
        extract_payload = build_extract_payload(case, common_oss)
        result.extract_status = post_json(client, args.base_url, "/extract/", extract_payload, "extract")
        if result.extract_status >= 400:
            result.ok = False
            return result

    result.ok = True
    return result


def is_local_qt_enabled(args: argparse.Namespace, case: Dict[str, Any]) -> bool:
    return bool(args.local_qt or case.get("localQt"))


def run_local_qt(case: Dict[str, Any], common_oss: Dict[str, Any], args: argparse.Namespace) -> None:
    local_image_dir = require_field(case, "localImageDir")
    if not os.path.isdir(local_image_dir):
        raise NotADirectoryError(f"localImageDir is not a directory: {local_image_dir}")

    from aqmi.config import Config
    from aqmi.qpipline.quality_pipline import QualityPipeline
    from aqmi.server.schema import QTResource
    from aqmi.postprocess.workflow import postprocess_joint_outputs
    from aqmi.utils.common import safe_remove_path
    from aqmi.utils.delivery import (
        dispatch_delivery,
        get_native_tif_local_path,
        is_delivery_configured,
    )
    from aqmi.utils.standalone import is_standalone_enabled, prepare_standalone_joint_cache

    config = Config.get_config()
    if not is_standalone_enabled(config):
        raise RuntimeError(
            "local QT flow requires config.toml [standalone].enabled = true "
            "so /extract can reuse standalone_cache/<taskId>"
        )

    task_id = require_field(case, "taskId")
    local_case_root = os.path.join(args.local_output_root, task_id)
    quality_dir = os.path.join(local_case_root, "quality")
    safe_remove_path(local_case_root)
    os.makedirs(quality_dir, exist_ok=True)

    resource = QTResource(**build_qt_payload(case, common_oss))
    print(f"LOCAL QT {local_image_dir} -> {quality_dir}")
    quality_model = QualityPipeline().run(
        resource,
        local_image_dir,
        quality_dir,
        config.metashape_software_path,
    )

    native_tif_local_path = get_native_tif_local_path(
        quality_dir,
        resource.regionName,
        resource.regionCode,
    )
    # 与 server/router/qt.py 保持一致：正射完成后执行裁剪 + 匀光匀色
    if os.path.isfile(native_tif_local_path):
        try:
            postprocess_result = postprocess_joint_outputs(native_tif_local_path)
            print(
                "postprocess complete: "
                f"enhanced={postprocess_result.enhanced_path}, "
                f"extract={postprocess_result.extract_path}, "
                f"cropped={getattr(postprocess_result, 'cropped_path', None)}, "
                f"crop_window={postprocess_result.crop_window}"
            )
        except Exception as postprocess_error:
            print(f"postprocess (crop/enhance) failed, continue with native tif: {postprocess_error}")
    else:
        print(f"native TIFF not found, skip postprocess: {native_tif_local_path}")
    delivery_configured, delivery_reason = is_delivery_configured()
    if args.skip_delivery:
        print("native TIFF delivery skipped by --skip-delivery")
    elif not delivery_configured:
        print(f"native TIFF delivery skipped: {delivery_reason}")
    else:
        delivery_result = dispatch_delivery(
            tif_path=native_tif_local_path,
            task_id=resource.taskId,
            task_name=resource.taskName,
            order_id=resource.orderId,
            region_name=resource.regionName,
            region_code=resource.regionCode,
        )
        if delivery_result.success:
            print(
                "native TIFF delivery started: "
                f"pid={delivery_result.pid}, objectKey={delivery_result.native_object_key}"
            )
        else:
            print(f"native TIFF delivery failed to start: {delivery_result.message}")

    cache_path = prepare_standalone_joint_cache(resource, quality_dir, config)
    print(f"standalone cache prepared: {cache_path}")
    print(json.dumps(quality_model.model_dump(), ensure_ascii=False, indent=2))

    if not (args.keep_local_work or args.keep_local_quality):
        safe_remove_path(local_case_root)


def run_local_extract(case: Dict[str, Any], common_oss: Dict[str, Any], args: argparse.Namespace) -> None:
    from aqmi.config import Config
    from aqmi.extract.predict import process as run_extract_process
    from aqmi.server.schema import ExtractResource
    from aqmi.utils.common import copy_file, safe_remove_path
    from aqmi.utils.standalone import (
        get_extract_tif_filename,
        get_standalone_task_cache_dir,
        resolve_standalone_joint_input,
    )

    config = Config.get_config()
    resource = ExtractResource(**build_extract_payload(case, common_oss))
    joint_path, reason = resolve_standalone_joint_input(resource, config)
    if not joint_path:
        raise RuntimeError(f"standalone cache unavailable for local extract: {reason}")

    task_id = require_field(case, "taskId")
    local_case_root = os.path.join(args.local_output_root, task_id)
    extract_input_dir = os.path.join(local_case_root, "extract_input")
    extract_output_dir = os.path.join(local_case_root, "extract_output")
    safe_remove_path(extract_input_dir)
    safe_remove_path(extract_output_dir)
    os.makedirs(extract_input_dir, exist_ok=True)

    tif_filename = get_extract_tif_filename(resource.regionName, resource.regionCode)
    copy_file(
        os.path.join(joint_path, tif_filename),
        os.path.join(extract_input_dir, tif_filename),
        ensure_parent=True,
    )

    print(f"LOCAL EXTRACT {extract_input_dir} -> {extract_output_dir}")
    if not run_extract_process(extract_input_dir, extract_output_dir):
        raise RuntimeError("local extract failed")

    land_count, min_land_area, sum_land_area = calculate_local_shp_farmland(extract_output_dir)
    print(
        "local extract result: "
        f"land_count={land_count}, min_land_area={min_land_area}, sum_land_area={sum_land_area}"
    )
    print(f"local extract output: {extract_output_dir}")

    safe_remove_path(extract_input_dir)
    if not (args.keep_local_work or args.keep_standalone_cache):
        safe_remove_path(get_standalone_task_cache_dir(config, resource.taskId))


def calculate_local_shp_farmland(shp_dir: str):
    from aqmi.utils.geo import read_shp

    attributes = read_shp(shp_dir)
    merged_attributes = [
        attr for attr in attributes
        if os.path.basename(attr.file_path).replace(".shp", "").endswith("merged")
    ]
    if not merged_attributes:
        # 与 aqmi.server.router.extract._calculate_shp_farmland 保持一致:
        # predict 现只输出 *_model1.shp，无 merged 时按 model1 统计
        merged_attributes = [
            attr for attr in attributes
            if os.path.basename(attr.file_path).replace(".shp", "").endswith("model1")
        ]
    if not merged_attributes:
        return 0, 0, 0

    areas = [data.get("mj", 0) for data in merged_attributes[0].data if "mj" in data]
    if not areas:
        return 0, 0, 0

    return len(areas), round(min(areas) / 1000, 1), int(sum(areas) / 1000)


def build_qt_payload(case: Dict[str, Any], common_oss: Dict[str, Any]) -> Dict[str, Any]:
    payload = build_base_payload(case, common_oss)
    payload["imageDir"] = resolve_image_dir(case)
    return payload


def build_extract_payload(case: Dict[str, Any], common_oss: Dict[str, Any]) -> Dict[str, Any]:
    return build_base_payload(case, common_oss)


def build_base_payload(case: Dict[str, Any], common_oss: Dict[str, Any]) -> Dict[str, Any]:
    payload = {
        "taskId": require_field(case, "taskId"),
        "taskName": case.get("taskName"),
        "orderId": case.get("orderId"),
        "regionName": require_field(case, "regionName"),
        "regionCode": require_field(case, "regionCode"),
        "baseResourceId": case.get("baseResourceId"),
        "baseDir": require_field(case, "baseDir"),
        "oss": build_oss_payload(case, common_oss),
    }
    return {key: value for key, value in payload.items() if value is not None}


def build_oss_payload(case: Dict[str, Any], common_oss: Dict[str, Any]) -> Dict[str, Any]:
    oss = copy.deepcopy(common_oss)
    oss.update(case.get("oss") or {})

    for field_name in ("endpoint", "accessKey", "secretKey", "bucketName"):
        if not oss.get(field_name):
            raise ValueError(f"missing oss.{field_name} for case {case.get('name') or case.get('taskId')}")

    return oss


def upload_local_images_if_needed(case: Dict[str, Any], common_oss: Dict[str, Any]) -> None:
    local_image_dir = case.get("localImageDir")
    if not local_image_dir:
        return

    image_dir = resolve_image_dir(case)
    oss = build_oss_payload(case, common_oss)
    client = S3Client(
        endpoint_url=oss["endpoint"],
        access_key=oss["accessKey"],
        secret_key=oss["secretKey"],
        bucket_name=oss["bucketName"],
    )

    print(f"UPLOAD {local_image_dir} -> s3://{oss['bucketName']}/{image_dir}")
    upload_paths = client.upload_folder(local_image_dir, image_dir)
    print(f"uploaded files={len(upload_paths)}")


def resolve_image_dir(case: Dict[str, Any]) -> str:
    image_dir = case.get("imageDir")
    if image_dir:
        return image_dir

    base_dir = require_field(case, "baseDir")
    return f"{str(base_dir).rstrip('/')}/images"


def require_field(case: Dict[str, Any], field_name: str) -> Any:
    value = case.get(field_name)
    if value is None or value == "":
        raise ValueError(f"missing required field '{field_name}' for case {case.get('name') or case.get('taskId')}")
    return value


def post_json(client: httpx.Client, base_url: str, path: str, payload: Dict[str, Any], label: str) -> int:
    url = f"{base_url.rstrip('/')}{path}"
    print(f"POST {url}")
    response = client.post(url, json=payload)
    print(f"{label} status={response.status_code}")

    try:
        body = response.json()
        print(json.dumps(body, ensure_ascii=False, indent=2))
    except ValueError:
        print(response.text)

    return response.status_code


def print_summary(results: List[FlowResult]) -> None:
    print("\nSummary")
    for result in results:
        status = "OK" if result.ok else "FAIL"
        print(
            f"- {status} {result.case_name} "
            f"qt={result.qt_status if result.qt_status is not None else '-'} "
            f"extract={result.extract_status if result.extract_status is not None else '-'}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
