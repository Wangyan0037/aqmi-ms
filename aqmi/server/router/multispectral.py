import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse
from httpx import ReadTimeout

from aqmi.config import Config
from aqmi.joint.run_ms_pipeline_runner import run_ms_pipeline
from aqmi.log import get_logger
from aqmi.s3 import S3Client
from aqmi.server.context import get_config
from aqmi.server.router import callback_supervisor
from aqmi.server.schema import MultispectralResource
from aqmi.utils.common import normalize_s3_prefix, safe_remove_path

router = APIRouter(prefix="/multispectral", tags=["multispectral"])

logger = get_logger(__name__)


def validate_multispectral_resource(resource: MultispectralResource) -> Optional[str]:
    required_fields = {
        "taskId": resource.taskId,
        "regionName": resource.regionName,
        "regionCode": resource.regionCode,
        "baseDir": resource.baseDir,
        "imageDir": resource.imageDir,
    }
    missing_fields = [name for name, value in required_fields.items() if not value]
    if missing_fields:
        return f"multispectral resource missing required fields: {', '.join(missing_fields)}"

    if resource.oss is None:
        return "multispectral resource missing required field: oss"

    if not resource.oss.endpoint:
        return "multispectral resource missing required field: oss.endpoint"

    return None


def to_java_date_string(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@router.post("/")
# 同步 def: 处理含 Metashape 子进程的长任务, 交由 Starlette 线程池执行(见 qt.py 同注)
def multispectral(
    resource: MultispectralResource,
    background_tasks: BackgroundTasks,
    config: Config = Depends(get_config),
    work_suffix: Optional[str] = None,
):
    start_time = datetime.now()
    validation_error = validate_multispectral_resource(resource)
    if validation_error:
        logger.error(validation_error)
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId or "unknown_task",
            "LAND_EXTRACT",
            {
                "success": False,
                "msg": validation_error,
                "resource": resource.model_dump(),
            },
        )
        return JSONResponse(status_code=400, content={"success": False, "msg": validation_error})

    oss = resource.oss
    client = S3Client(
        endpoint_url=oss.endpoint,
        access_key=oss.accessKey,
        secret_key=oss.secretKey,
        bucket_name=oss.bucketName,
    )

    s3_base_dir = resource.baseDir[1:] if resource.baseDir.startswith("/") else resource.baseDir

    base_task_id = f"{resource.taskId}_{work_suffix}" if work_suffix else resource.taskId

    tmp_path = os.path.join(config.tmp_path, base_task_id)
    os.makedirs(tmp_path, exist_ok=True)

    local_images_dir = os.path.join(tmp_path, "images")
    os.makedirs(local_images_dir, exist_ok=True)

    base_path = os.path.join(config.output_path, base_task_id, "multispectral")
    os.makedirs(base_path, exist_ok=True)

    ortho_export = os.path.join(base_path, "orthomosaic.tif")

    # cropOutputPath 语义: 最终成果路径。不裁剪时即正射输出路径; 裁剪时正射
    # 固定在 ortho_export(NDVI 仍按原生范围派生), 裁剪成品写到 cropOutputPath。
    # (服务无 Metashape 模块, 管线以 metashape.exe -r pipeline_with_crop.py
    # 子进程运行, 智能裁剪/NDVI/金字塔都在该子进程内完成。)
    use_smart_crop = bool(resource.useSmartCrop)
    if use_smart_crop:
        export_path = os.path.abspath(ortho_export)
        smart_crop_path = (
            os.path.abspath(resource.cropOutputPath)
            if resource.cropOutputPath
            else os.path.splitext(export_path)[0] + "_cropped.tif"
        )
    else:
        export_path = os.path.abspath(resource.cropOutputPath or ortho_export)
        smart_crop_path = None

    final_output_path = export_path
    upload_paths = []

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
                    "resource": resource.model_dump(),
                },
            )
            return JSONResponse(status_code=500, content={"success": False, "msg": msg})

        client.download_folder(s3_image_dir, local_images_dir)

        pipeline_ok = run_ms_pipeline(
            photos_folder=local_images_dir,
            export_path=export_path,
            metashape_path=config.metashape_software_path,
            report_project_name=resource.reportProjectName or resource.taskName,
            metashape_language=resource.metashapeLanguage,
            skip_calibrate_reflectance=resource.skipCalibrateReflectance,
            skip_normalize_reflectance=resource.skipNormalizeReflectance,
            reflectance_divisor=resource.reflectanceDivisor,
            ms_bands=resource.msBands,
            use_smart_crop=use_smart_crop,
            crop_output=smart_crop_path,
        )

        if not pipeline_ok:
            raise RuntimeError("multispectral pipeline failed")

        if use_smart_crop:
            if os.path.isfile(smart_crop_path):
                final_output_path = smart_crop_path
            else:
                logger.warning(
                    "smart crop skipped or failed (no crop output), "
                    "keep multispectral orthomosaic as final output"
                )

        s3_joint_dir = normalize_s3_prefix(f"{s3_base_dir}/quality/joint")
        ndvi_path = None
        try:
            from aqmi_ms.utils.gdal import default_ndvi_output_path

            ndvi_path = default_ndvi_output_path(export_path)
        except Exception as e:
            logger.warning(f"resolve NDVI path failed: {e}")

        # 输出 tif 统一构建外置金字塔(.ovr)，供 GIS 软件快速打开
        # (pipeline_with_crop 已建过; 此处兜底补漏, 已有时自动跳过)
        try:
            from aqmi.utils.raster_preview import build_raster_pyramids

            for tif_path in (export_path, smart_crop_path, ndvi_path):
                if tif_path and os.path.isfile(tif_path):
                    build_raster_pyramids(tif_path)
        except Exception as e:
            logger.warning(f"multispectral pyramid build failed: {e}")

        for local_file_path in (export_path, smart_crop_path, ndvi_path):
            if local_file_path and os.path.isfile(local_file_path):
                upload_paths.append(
                    client.upload_file(
                        local_file_path,
                        f"{s3_joint_dir}/{os.path.basename(local_file_path)}",
                    )
                )

        report_path = os.path.join(base_path, "processing_report_multispectral.pdf")
        if os.path.isfile(report_path):
            upload_paths.append(
                client.upload_file(
                    report_path,
                    f"{s3_joint_dir}/{os.path.basename(report_path)}",
                )
            )

        background_tasks.add_task(
            callback_supervisor,
            resource.taskId,
            "LAND_EXTRACT",
            {
                "success": True,
                "processType": "multispectral",
                "resource": resource.model_dump(),
                "outputPath": final_output_path,
                "orthomosaicPath": export_path,
                "smartCropPath": smart_crop_path if smart_crop_path and os.path.isfile(smart_crop_path) else None,
                "ndviPath": ndvi_path if ndvi_path and os.path.isfile(ndvi_path) else None,
                "uploadPaths": upload_paths,
                "startTime": to_java_date_string(start_time),
                "endTime": to_java_date_string(datetime.now()),
            },
        )

        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "data": {
                    "processType": "multispectral",
                    "outputPath": final_output_path,
                    "orthomosaicPath": export_path,
                    "smartCropPath": smart_crop_path if smart_crop_path and os.path.isfile(smart_crop_path) else None,
                    "ndviPath": ndvi_path if ndvi_path and os.path.isfile(ndvi_path) else None,
                    "uploadPaths": upload_paths,
                },
            },
        )
    except ReadTimeout as e:
        logger.error("callback supervisor timeout")
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    except Exception as e:
        logger.error(f"multispectral has error {e}")
        background_tasks.add_task(
            callback_supervisor,
            resource.taskId,
            "LAND_EXTRACT",
            {
                "success": False,
                "msg": str(e),
                "processType": "multispectral",
                "resource": resource.model_dump(),
            },
        )
        return JSONResponse(status_code=500, content={"success": False, "msg": str(e)})
    finally:
        safe_remove_path(tmp_path)
