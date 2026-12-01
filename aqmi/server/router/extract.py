import os
from typing import Optional
from fastapi import APIRouter, BackgroundTasks
from fastapi.params import Depends
from fastapi.responses import JSONResponse
from httpx import ReadTimeout

from aqmi.config import Config
from aqmi.extract.predict import process
from aqmi.log import get_logger
from aqmi.s3 import S3Client
from aqmi.server.context import get_config
from aqmi.server.router import callback_supervisor
from aqmi.server.schema import ExtractResource
from aqmi.utils.common import copy_file, normalize_s3_prefix, safe_remove_path
from aqmi.utils.geo import generate_farmland_image, read_shp
from aqmi.utils.standalone import (
    StandaloneTaskLockError,
    acquire_standalone_task_lock,
    get_extract_tif_filename,
    get_standalone_task_cache_dir,
    is_standalone_enabled,
    resolve_standalone_joint_input,
)
from aqmi.utils.text import split_fetch

router = APIRouter(prefix="/extract", tags=['extract'])

logger = get_logger(__name__)


def validate_extract_resource(resource: ExtractResource) -> Optional[str]:
    required_fields = {
        "taskId": resource.taskId,
        "regionName": resource.regionName,
        "regionCode": resource.regionCode,
        "baseDir": resource.baseDir,
    }
    missing_fields = [name for name, value in required_fields.items() if not value]
    if missing_fields:
        return f"extract resource missing required fields: {', '.join(missing_fields)}"

    if resource.oss is None:
        return "extract resource missing required field: oss"

    if not resource.oss.endpoint:
        return "extract resource missing required field: oss.endpoint"

    return None


@router.post('/')
# 同步 def: 处理含模型推理的长任务, 交由 Starlette 线程池执行(见 qt.py 同注)
def extract(resource: ExtractResource,
                  background_tasks: BackgroundTasks,
                  config: Config = Depends(get_config)):

    validation_error = validate_extract_resource(resource)
    if validation_error:
        logger.error(validation_error)
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId or "unknown_task",
            "LAND_GOVERNANCE",
            {"success": False, "msg": validation_error, "resource": resource.model_dump()},
        )
        return JSONResponse(status_code=400, content={"success": False, "msg": validation_error})

    oss = resource.oss
    client = S3Client(endpoint_url=oss.endpoint, access_key=oss.accessKey,
                      secret_key=oss.secretKey, bucket_name=oss.bucketName)

    s3_base_dir = resource.baseDir

    if s3_base_dir.startswith('/'):
        s3_base_dir = s3_base_dir[1:]

    # make tmp path
    tmp_path = os.path.join(
        config.tmp_path, f'{resource.taskId}')

    os.makedirs(tmp_path, exist_ok=True)

    standalone_enabled = is_standalone_enabled(config)
    standalone_lock = None
    if standalone_enabled:
        try:
            standalone_lock = acquire_standalone_task_lock(config, resource.taskId, "extract")
        except StandaloneTaskLockError as e:
            logger.warning(
                "standalone lock conflict in /extract: "
                f"{e}; impact=current request returns 409 and should be retried later"
            )
            safe_remove_path(tmp_path)
            return JSONResponse(status_code=409, content={"success": False, "msg": str(e)})

    tmp_joint_path = _resolve_joint_input_path(resource, config)

    if tmp_joint_path:
        logger.info(f"standalone enabled, reuse standalone joint cache: {tmp_joint_path}")
    else:
        # download joint to tmp
        tmp_joint_path = os.path.join(
            tmp_path, 'joint')

        os.makedirs(tmp_joint_path, exist_ok=True)

        try:
            s3_joint_dir = normalize_s3_prefix(f"{s3_base_dir}/quality/joint")
            if client.exists(s3_joint_dir) is False:
                msg = f"{s3_joint_dir} image dir not found."
                logger.error(msg)
                background_tasks.add_task(callback_supervisor, resource.taskId, "LAND_GOVERNANCE", {
                    "success": False, "msg": msg, "resource": resource.model_dump()})
                safe_remove_path(tmp_path)
                _cleanup_standalone_extract_state(config, resource, standalone_lock)
                return JSONResponse(status_code=500, content={"success": False, "msg": msg})

            client.download_folder(s3_joint_dir, tmp_joint_path)
        except Exception as e:
            background_tasks.add_task(callback_supervisor, resource.taskId, "LAND_GOVERNANCE", {
                "success": False, "msg": str(e), "resource": resource.model_dump()})
            safe_remove_path(tmp_path)
            _cleanup_standalone_extract_state(config, resource, standalone_lock)
            return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})

    # copy tif to extract path
    tmp_extract_path = os.path.join(tmp_path, 'extract')
    os.makedirs(tmp_extract_path, exist_ok=True)

    try:
        _copy_tif_tmp_dir(resource, tmp_joint_path, tmp_extract_path)
    except Exception as e:
        safe_remove_path(tmp_path)
        background_tasks.add_task(callback_supervisor, resource.taskId, "LAND_GOVERNANCE", {
            "success": False, "msg": str(e), "resource": resource.model_dump()})
        _cleanup_standalone_extract_state(config, resource, standalone_lock)
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})

    # build base dirs
    base_path = os.path.join(
        config.output_path, f"{resource.taskId}")

    extract_output_path = os.path.join(base_path, 'extract')

    try:
        result = process(tmp_extract_path, extract_output_path)

        logger.info(f"extract result {result}")

        if not result:
            background_tasks.add_task(callback_supervisor, resource.taskId, "LAND_GOVERNANCE", {
                "success": False, "msg": "extract failed"})

            return JSONResponse(status_code=500, content={"success": False, "msg": "extract failed"})

        s3_extract_path = f"{s3_base_dir}/extract"
        # generate farmland detail jpeg
        farmland_output_path = os.path.join(
            extract_output_path, 'farmland.jpeg')

        _generate_farmland_classification_land_image(f"{split_fetch(resource.regionName, '/', True)}农田提取结果",
                                                     extract_output_path, farmland_output_path)

        s3_farmland_path = client.upload_file(farmland_output_path,
                           f"{s3_extract_path}/farmland.jpeg")

        merged_files_dir = os.path.join(extract_output_path, 'merged')

        os.makedirs(merged_files_dir, exist_ok=True)

        # extract to shp maybe include model1 (merged/model2 为历史产物，
        # predict 现只输出 model1，保留匹配以兼容将来恢复)
        # create temp dir save shp files
        merged_files = [
            f for f in os.listdir(extract_output_path)
            if ("merged" in f or "model1" in f or "model2" in f)
            and os.path.isfile(os.path.join(extract_output_path, f))
        ]

        for merged_file in merged_files:
            src = os.path.join(extract_output_path, merged_file)
            dst = os.path.join(merged_files_dir, merged_file)
            copy_file(src, dst, ensure_parent=True)

        upload_paths = client.upload_folder(
            merged_files_dir, s3_extract_path)
        
        # add farmland jpeg
        upload_paths.append(s3_farmland_path)

        # statistic calculate shp farmland
        land_count, min_land_area, sum_land_area = _calculate_shp_farmland(
            extract_output_path)

        background_tasks.add_task(callback_supervisor, resource.taskId, 'LAND_GOVERNANCE', {
            "landCount": land_count,
            "minLandArea": min_land_area,
            "sumLandArea": sum_land_area,
            "extractPath": s3_extract_path,
            "resource": resource.model_dump(),
            "uploadPaths": upload_paths,
            "success": True})

        return JSONResponse(status_code=200, content={"success": True,
                                                      "data": {"land_count": land_count,
                                                               "min_land_area": min_land_area,
                                                               "sum_land_area": sum_land_area, }})
    except ReadTimeout as e:
        logger.error(f"callback supervisor timeout")
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    except Exception as e:
        logger.error(f"extract has error {e}")
        background_tasks.add_task(callback_supervisor, resource.taskId, "LAND_GOVERNANCE", {
            "success": False, "msg": str(e), "resource": resource.model_dump()})
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    finally:
        import matplotlib.pyplot as plt
        plt.close('all')
        safe_remove_path(tmp_path)
        safe_remove_path(base_path)
        _cleanup_standalone_extract_state(config, resource, standalone_lock)


def _copy_tif_tmp_dir(resource: ExtractResource, tmp_joint_path: str, tmp_extract_path: str):
    file_name = get_extract_tif_filename(resource.regionName, resource.regionCode)
    tif_file = _resolve_extract_tif_path(tmp_joint_path, file_name)
    target_filepath = os.path.join(tmp_extract_path, file_name)
    copy_file(tif_file, target_filepath, ensure_parent=True)


def _cleanup_standalone_extract_state(config: Config, resource: ExtractResource, standalone_lock):
    try:
        if is_standalone_enabled(config):
            safe_remove_path(get_standalone_task_cache_dir(config, resource.taskId))
    finally:
        if standalone_lock:
            standalone_lock.release()


def _resolve_joint_input_path(resource: ExtractResource, config: Config) -> Optional[str]:
    joint_path, reason = resolve_standalone_joint_input(resource, config)
    if joint_path:
        return joint_path

    if is_standalone_enabled(config):
        logger.warning(f"standalone joint cache unavailable, fallback to s3 download: {reason}")
    return None


def _resolve_extract_tif_path(tmp_joint_path: str, file_name: str) -> str:
    canonical_path = os.path.join(tmp_joint_path, file_name)
    if os.path.isfile(canonical_path):
        return canonical_path

    if os.path.exists(canonical_path):
        raise RuntimeError(
            "Extract TIFF path exists but is not a regular file: "
            f"{os.path.relpath(canonical_path, tmp_joint_path)}"
        )

    raise FileNotFoundError(
        f"Expected extract TIFF not found under quality/joint root: {file_name}"
    )


def _calculate_shp_farmland(shp_dir: str):
    """
    calculate land data. include min_land_area, land_count, sum_land_area

    Args:
        shp_dir: save shp directory
    """
    attributes = read_shp(shp_dir)

    merged_attributes = [
        attr for attr in attributes
        if os.path.basename(attr.file_path).replace('.shp', '').endswith('merged')
    ]

    if not merged_attributes:
        # predict 当前只输出 *_model1.shp（旱田模型，无 merged/model2 产物），
        # 无 merged 时按 model1 统计
        merged_attributes = [
            attr for attr in attributes
            if os.path.basename(attr.file_path).replace('.shp', '').endswith('model1')
        ]

    if not merged_attributes:
        return 0, 0, 0

    attribute = merged_attributes[0]

    areas = [data.get('mj', 0) for data in attribute.data if 'mj' in data]

    if len(areas) == 0:
        return 0, 0, 0

    land_count = len(areas)
    min_land_area = min(areas)
    sum_land_area = sum(areas)

    min_land_area = round(min_land_area / 1000, 1)
    sum_land_area = int(sum_land_area / 1000)

    return land_count, min_land_area, sum_land_area


def _generate_farmland_classification_land_image(title: str, shp_dir: str, output_path: str):
    attributes = read_shp(shp_dir)

    dry_field = None
    paddy_field = None

    for attr in attributes:
        if "model1" in attr.file_path:
            dry_field = attr
        if "model2" in attr.file_path:
            paddy_field = attr

    generate_farmland_image(dry_field, paddy_field, output_path, title)
