import json
import os
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import JSONResponse

from aqmi.config import Config
from aqmi.log import get_logger
from aqmi.qpipline.quality_pipline import QualityPipeline
from aqmi.s3 import S3Client
from aqmi.server.context import get_config, get_quality_pipeline
from aqmi.server.router.multispectral import multispectral as multispectral_process
from aqmi.server.router.qt import qt as visible_process
from aqmi.server.schema import ProcessResource, QTResource, MultispectralResource
from aqmi.constant import DJI_MS_BAND_PATTERN as _MS_PATTERN, DJI_RGB_PATTERN as _VISIBLE_PATTERN
from aqmi.utils.common import normalize_s3_prefix

router = APIRouter(prefix="/process", tags=["process"])

logger = get_logger(__name__)

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".dng", ".raw", ".cr2", ".nef", ".arw")


def _extract_response_payload(response: JSONResponse):
    body = response.body
    if not body:
        return {}
    if isinstance(body, bytes):
        return json.loads(body.decode("utf-8"))
    if isinstance(body, str):
        return json.loads(body)
    return body


def _detect_process_types(keys: List[str]) -> List[str]:
    visible = False
    multispectral = False

    for key in keys:
        name = os.path.basename(key)
        lower_name = name.lower()
        if _MS_PATTERN.search(name):
            multispectral = True
        elif _VISIBLE_PATTERN.search(name):
            visible = True
        elif lower_name.endswith(_IMAGE_EXTENSIONS):
            visible = True

    detected = []
    if visible:
        detected.append("visible")
    if multispectral:
        detected.append("multispectral")
    return detected


def _payload_success(payload) -> bool:
    """子路由响应体的 success 标志; 形状异常(空体/非dict)按失败处理。

    成败回调由各子路由自行如实上报, 这里只决定 /process 外层
    HTTP 响应的 success 与状态码, 避免子任务失败仍返回成功。
    """
    return isinstance(payload, dict) and bool(payload.get("success"))


def _run_visible(
    resource: ProcessResource,
    background_tasks: BackgroundTasks,
    pipeline: QualityPipeline,
    config: Config,
    work_suffix: Optional[str] = None,
):
    qt_resource = QTResource(**resource.model_dump())
    response = visible_process(
        qt_resource,
        background_tasks=background_tasks,
        pipeline=pipeline,
        config=config,
        work_suffix=work_suffix,
    )
    return _extract_response_payload(response)


def _run_multispectral(
    resource: ProcessResource,
    background_tasks: BackgroundTasks,
    config: Config,
    work_suffix: Optional[str] = None,
):
    ms_resource = MultispectralResource(**resource.model_dump())
    response = multispectral_process(
        ms_resource,
        background_tasks=background_tasks,
        config=config,
        work_suffix=work_suffix,
    )
    return _extract_response_payload(response)


@router.post("/")
# 同步 def: 可见光/多光谱子处理均为同步长任务, 整体交由 Starlette 线程池执行
def process(
    resource: ProcessResource,
    background_tasks: BackgroundTasks,
    pipeline: QualityPipeline = Depends(get_quality_pipeline),
    config: Config = Depends(get_config),
):
    oss = resource.oss
    client = S3Client(
        endpoint_url=oss.endpoint,
        access_key=oss.accessKey,
        secret_key=oss.secretKey,
        bucket_name=oss.bucketName,
    )

    s3_image_dir = normalize_s3_prefix(resource.imageDir)
    if client.exists(s3_image_dir) is False:
        msg = f"{s3_image_dir} image dir not found."
        return JSONResponse(status_code=500, content={"success": False, "msg": msg})

    process_type = resource.processType
    if process_type == "visible":
        result = _run_visible(resource, background_tasks, pipeline, config)
        ok = _payload_success(result)
        return JSONResponse(
            status_code=200 if ok else 500,
            content={"success": ok, "data": result},
            background=background_tasks,
        )

    if process_type == "multispectral":
        result = _run_multispectral(resource, background_tasks, config)
        ok = _payload_success(result)
        return JSONResponse(
            status_code=200 if ok else 500,
            content={"success": ok, "data": result},
            background=background_tasks,
        )

    keys = client.list_keys(s3_image_dir)
    detected_types = _detect_process_types(keys)

    if process_type == "auto":
        run_types = detected_types
    else:
        run_types = ["visible", "multispectral"]

    if not run_types:
        return JSONResponse(
            status_code=400,
            content={"success": False, "msg": "no visible or multispectral images detected"},
        )

    results = {}
    for run_type in run_types:
        if run_type == "visible":
            results["visible"] = _run_visible(
                resource,
                background_tasks,
                pipeline,
                config,
                work_suffix="visible",
            )
        elif run_type == "multispectral":
            results["multispectral"] = _run_multispectral(
                resource,
                background_tasks,
                config,
                work_suffix="multispectral",
            )

    all_ok = all(_payload_success(payload) for payload in results.values())
    return JSONResponse(
        status_code=200 if all_ok else 500,
        content={
            "success": all_ok,
            "data": {
                "processType": process_type,
                "detectedTypes": detected_types,
                "results": results,
            },
        },
        background=background_tasks,
    )
