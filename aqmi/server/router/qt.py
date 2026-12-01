import os
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from httpx import ReadTimeout
from datetime import datetime

from aqmi.config import Config
from aqmi.log import get_logger
from aqmi.qpipline.quality_pipline import QualityPipeline
from aqmi.s3 import S3Client
from aqmi.server.context import get_config, get_quality_pipeline
from aqmi.server.router import callback_supervisor
from aqmi.server.schema import QTResource
from aqmi.postprocess.workflow import postprocess_joint_outputs
from aqmi.utils.common import normalize_s3_prefix, safe_remove_path
from aqmi.utils.delivery import (
    dispatch_delivery,
    get_native_tif_local_path,
    get_native_tif_relative_path,
    is_delivery_configured,
)
from aqmi.utils.standalone import (
    StandaloneTaskLockError,
    acquire_standalone_task_lock,
    get_standalone_task_cache_dir,
    is_standalone_enabled,
    prepare_standalone_joint_cache,
)

router = APIRouter(prefix="/qt", tags=['qt'])

logger = get_logger(__name__)


def validate_qt_resource(resource: QTResource) -> Optional[str]:
    required_fields = {
        "taskId": resource.taskId,
        "regionName": resource.regionName,
        "regionCode": resource.regionCode,
        "baseDir": resource.baseDir,
        "imageDir": resource.imageDir,
    }
    missing_fields = [name for name, value in required_fields.items() if not value]
    if missing_fields:
        return f"qt resource missing required fields: {', '.join(missing_fields)}"

    if resource.oss is None:
        return "qt resource missing required field: oss"

    if not resource.oss.endpoint:
        return "qt resource missing required field: oss.endpoint"

    return None


def to_java_date_string(dt: datetime) -> str:
    """格式化成 Java 能识别的 yyyy-MM-dd HH:mm:ss"""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def ensure_native_tif_exists(native_tif_local_path: str) -> None:
    if not os.path.isfile(native_tif_local_path):
        raise FileNotFoundError(f"Native TIFF not found: {native_tif_local_path}")


@router.post('/')
# 同步 def: Starlette 自动把整个处理函数放入线程池执行, 避免小时级的
# Metashape/后处理任务阻塞事件循环(期间 /health 等全部请求无响应)
def qt(resource: QTResource,
             background_tasks: BackgroundTasks,
             pipeline: QualityPipeline = Depends(get_quality_pipeline),
             config: Config = Depends(get_config),
             work_suffix: Optional[str] = None):

    start_time = datetime.now()
    delivery_started = False
    delivery_object_key = None
    validation_error = validate_qt_resource(resource)
    if validation_error:
        logger.error(validation_error)
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId or "unknown_task",
            "LAND_EXTRACT",
            {
                "success": False,
                "msg": validation_error,
                "qualityStartTime": to_java_date_string(start_time),
                "qualityEndTime": to_java_date_string(datetime.now()),
                "resource": resource.model_dump(),
            },
        )
        return JSONResponse(status_code=400, content={"success": False, "msg": validation_error})

    oss = resource.oss
    client = S3Client(endpoint_url=oss.endpoint, access_key=oss.accessKey,
                      secret_key=oss.secretKey, bucket_name=oss.bucketName)

    # build base dirs
    base_task_id = f"{resource.taskId}_{work_suffix}" if work_suffix else resource.taskId
    base_path = os.path.join(
        config.output_path, base_task_id)
    standalone_lock = None

    standalone_enabled = is_standalone_enabled(config)

    if standalone_enabled:
        try:
            standalone_lock = acquire_standalone_task_lock(config, resource.taskId, "qt")
        except StandaloneTaskLockError as e:
            logger.warning(
                "standalone lock conflict in /qt: "
                f"{e}; impact=current request returns 409 and should be retried later"
            )
            return JSONResponse(status_code=409, content={"success": False, "msg": str(e)})

    try:
        if os.path.exists(base_path) is False:
            os.makedirs(base_path, exist_ok=True)

        if standalone_enabled:
            old_cache_path = get_standalone_task_cache_dir(config, resource.taskId)
            safe_remove_path(old_cache_path)

        local_images_dir = os.path.join(base_path, 'images')
        os.makedirs(local_images_dir, exist_ok=True)
    except Exception as e:
        if standalone_lock:
            standalone_lock.release()
        safe_remove_path(base_path)
        logger.error(f"qt setup has error {e}")
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId,
            "LAND_EXTRACT",
            {"success": False, "msg": str(e), "resource": resource.model_dump()},
        )
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})

    try:
        s3_image_dir = normalize_s3_prefix(resource.imageDir)
        if client.exists(s3_image_dir) is False:
            msg = f"{s3_image_dir} image dir not found."
            logger.error(msg)
            background_tasks.add_task(
                callback_supervisor,
                resource.taskId,
                "LAND_EXTRACT",
                {
                    "success": False,
                    "msg": msg,
                    "qualityStartTime": to_java_date_string(start_time),
                    "qualityEndTime": to_java_date_string(datetime.now()),
                    "resource": resource.model_dump(),
                },
            )
            return JSONResponse(status_code=500, content={"success": False, "msg": msg})

        client.download_folder(s3_image_dir, local_images_dir)
        # create local quality dir
        quality_dir = os.path.join(base_path, 'quality')
        quality_model = pipeline.run(
            resource, local_images_dir, quality_dir, config.metashape_software_path)

        # upload quality process data. like metashape file, fog log, hight stability etc..
        s3_base_dir = resource.baseDir

        if s3_base_dir.startswith('/'):
            s3_base_dir = s3_base_dir[1:]

        s3_quality_dir = f"{s3_base_dir}/quality"
        native_tif_relative_path = get_native_tif_relative_path(resource.regionName, resource.regionCode)
        native_tif_local_path = get_native_tif_local_path(
            quality_dir,
            resource.regionName,
            resource.regionCode,
        )
        delivery_configured, delivery_reason = is_delivery_configured()
        ensure_native_tif_exists(native_tif_local_path)

        exclude_native_tif = False

        # 裁剪 + 匀光匀色：在 quality_dir 生成 <stem>_extract.tif / <stem>_enhanced.tif，
        # 随下方 upload_folder(quality_dir, ...) 一并上传
        try:
            postprocess_result = postprocess_joint_outputs(native_tif_local_path)
            logger.info(
                "postprocess complete: "
                f"rgb={postprocess_result.rgb_path}, "
                f"cropped={postprocess_result.cropped_path}, "
                f"enhanced={postprocess_result.enhanced_path}, "
                f"extract={postprocess_result.extract_path}, "
                f"crop_window={postprocess_result.crop_window}"
            )
        except Exception as postprocess_error:
            logger.warning(
                "postprocess (crop/enhance) failed, continue with native tif only: "
                f"{postprocess_error}"
            )

        # /qt main flow succeeds, then asynchronously deliver the native TIFF to standalone delivery storage.
        if not delivery_configured:
            logger.info(f"Original imagery continues with business storage: {delivery_reason}")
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
                exclude_native_tif = True
                delivery_started = True
                delivery_object_key = delivery_result.native_object_key
                logger.info("Original imagery delivery started")
            else:
                logger.warning(f"Original imagery delivery failed: {delivery_result.message}")
                logger.info("Original imagery will continue with business storage")

        # upload quality process data. like metashape file, fog log, hight stability etc..
        upload_paths = client.upload_folder(
            quality_dir,
            s3_quality_dir,
            exclude_relative_paths={native_tif_relative_path} if exclude_native_tif else None,
        )

        if standalone_enabled:
            try:
                cache_path = prepare_standalone_joint_cache(resource, quality_dir, config)
                logger.info(f"standalone joint cache prepared: {cache_path}")
            except Exception as cache_error:
                logger.warning(f"standalone joint cache prepare failed: {cache_error}")

        background_tasks.add_task(
            callback_supervisor,
            resource.taskId,
            "LAND_EXTRACT",
            {
                "success": True,
                **quality_model.model_dump(),
                "resource": resource.model_dump(),
                "uploadPaths": upload_paths,
                "qualityStartTime": to_java_date_string(start_time),
                "qualityEndTime": to_java_date_string(datetime.now()),
            },
        )
        return JSONResponse(status_code=200, content={"success": True, "data": {**quality_model.model_dump()}})
    except ReadTimeout as e:
        if delivery_started:
            logger.error(
                "callback supervisor timeout after delivery started: "
                f"taskId={resource.taskId}, nativeObjectKey={delivery_object_key}"
            )
        else:
            logger.error("callback supervisor timeout")
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    except Exception as e:
        if delivery_started:
            logger.error(
                "qt has error after delivery started: "
                f"taskId={resource.taskId}, nativeObjectKey={delivery_object_key}, error={e}"
            )
        else:
            logger.error(f"qt has error {e}")
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId,
            "LAND_EXTRACT",
            {"success": False, "msg": str(e), "resource": resource.model_dump()},
        )
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    finally:
        try:
            safe_remove_path(base_path)
        finally:
            if standalone_lock:
                standalone_lock.release()
        
