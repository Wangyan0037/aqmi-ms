#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多光谱管线运行器: `metashape.exe -r aqmi_ms/joint/pipeline_with_crop.py` 子进程封装。

服务端(uvicorn venv)里没有 Metashape 模块, 多光谱管线不能进程内 import
(aqmi_ms.joint.pipeline_noninteract 顶层 import Metashape), 必须与可见光
run_pipeline_runner 同模式以子进程运行。本模块只做子进程调度, 不 import
任何 Metashape 依赖, 可安全地在服务进程内使用。
"""

import os
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from aqmi.joint.run_pipeline_runner import (
    DEFAULT_PIPELINE_TIMEOUT_SECONDS,
    MetashapePipelineRunner,
)
from aqmi.log import get_logger

logger = get_logger(__name__)

_MS_SCRIPT_RELPATH = Path("aqmi_ms") / "joint" / "pipeline_with_crop.py"


def _ms_script_path():
    repo_root = Path(__file__).resolve().parents[2]
    script_path = repo_root / _MS_SCRIPT_RELPATH
    if not script_path.exists():
        raise FileNotFoundError(f"多光谱管线脚本不存在: {script_path}")
    return script_path


def _stream_process_output(process, log_file):
    from aqmi.utils.metashape_output import is_spam_line, prepare_console_safe_print

    prepare_console_safe_print()
    try:
        for line in process.stdout:
            log_file.write(line)
            log_file.flush()
            if not is_spam_line(line):
                print(line.rstrip())
    except Exception as e:
        print(f"读取多光谱管线输出时出错: {e}")


def _terminate_process(process):
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            print("多光谱管线进程强制终止后仍未退出")


def run_ms_pipeline(
    photos_folder,
    export_path,
    metashape_path=None,
    timeout=DEFAULT_PIPELINE_TIMEOUT_SECONDS,
    report_project_name=None,
    metashape_language=None,
    skip_calibrate_reflectance=False,
    skip_normalize_reflectance=False,
    reflectance_divisor=None,
    ms_bands=None,
    use_smart_crop=False,
    crop_output=None,
):
    """以子进程运行多光谱管线(正射 + 可选智能裁剪 + NDVI + 金字塔)。

    Args:
        photos_folder: 多光谱照片文件夹(服务端已从 S3 下载到本地)
        export_path: 正射导出路径(<name>.tif, NDVI 派生为 <name>_ndvi.tif)
        metashape_path: metashape.exe 路径; None 时复用可见光 runner 的自动检测
        timeout: 超时秒数; None 或 <=0 表示不限制
        report_project_name / metashape_language: 透传管线
        skip_calibrate_reflectance / skip_normalize_reflectance: 跳过对应阶段
        reflectance_divisor: 反射率归一化除数; None 走管线默认(32768)
        ms_bands: 保留的多光谱波段索引列表; None 走管线默认([1,2,3,4])
        use_smart_crop: True 时不传 --no-crop(执行智能裁剪阶段)
        crop_output: 裁剪成品输出路径; None 时管线默认 <export>_cropped.tif

    Returns:
        bool: 子进程是否成功退出(退出码 0)
    """
    # 复用可见光 runner 的 metashape 路径检测/日志目录/照片计数等设施
    runner = MetashapePipelineRunner(metashape_path)
    if not runner.metashape_path:
        logger.error("无法找到 Metashape, 请配置 AQMI_METASHAPE_SOFTWARE_PATH")
        return False
    if not os.path.exists(photos_folder):
        logger.error(f"照片文件夹不存在: {photos_folder}")
        return False

    effective_timeout = timeout if (timeout is not None and timeout > 0) else None

    try:
        script_path = _ms_script_path()
        log_path = runner._create_log_file(f"ms_pipeline_{Path(photos_folder).name}")

        cmd = [
            runner.metashape_path, "-r", str(script_path),
            photos_folder,
            "--export-path", export_path,
        ]
        if report_project_name:
            cmd.extend(["--report-project-name", report_project_name])
        if metashape_language:
            cmd.extend(["--metashape-language", metashape_language])
        if skip_calibrate_reflectance:
            cmd.append("--skip-calibrate-reflectance")
        if skip_normalize_reflectance:
            cmd.append("--skip-normalize-reflectance")
        if reflectance_divisor:
            cmd.extend(["--reflectance-divisor", str(int(reflectance_divisor))])
        if ms_bands:
            cmd.extend(["--ms-bands", ",".join(str(int(b)) for b in ms_bands)])
        if crop_output:
            cmd.extend(["--crop-output", crop_output])
        if not use_smart_crop:
            cmd.append("--no-crop")

        image_count = runner._count_image_files(photos_folder)
        print(f"正在运行多光谱管线: {script_path}")
        print(f"照片文件夹: {photos_folder}")
        print(f"导出路径: {export_path}")
        print(f"智能裁剪: {'开启' if use_smart_crop else '关闭'}")
        if use_smart_crop and crop_output:
            print(f"裁剪输出: {crop_output}")
        print(f"日志文件: {log_path}")
        print(f"照片数量: {image_count}")
        print(f"超时时间: {runner._format_timeout(effective_timeout)}")
        print(f"命令: {' '.join(cmd)}")
        print("-" * 50)

        start_time = time.time()
        with open(log_path, "w", encoding="utf-8") as log_file:
            log_file.write(f"多光谱管线运行日志 - {datetime.now()}\n")
            log_file.write(f"照片文件夹: {photos_folder}\n")
            log_file.write(f"导出路径: {export_path}\n")
            log_file.write(f"命令: {' '.join(cmd)}\n")
            log_file.write("-" * 50 + "\n")

            from aqmi.utils.metashape_output import child_env_utf8, prepare_console_safe_print

            prepare_console_safe_print()
            process = subprocess.Popen(
                cmd,
                env=child_env_utf8(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                encoding="utf-8",
                errors="replace",
            )

            output_thread = threading.Thread(
                target=_stream_process_output,
                args=(process, log_file),
                daemon=True,
            )
            output_thread.start()

            try:
                process.wait(timeout=effective_timeout)
            except subprocess.TimeoutExpired:
                print(f"多光谱管线运行超时 ({effective_timeout}秒)，强制终止...")
                _terminate_process(process)
                return False
            finally:
                runner._join_output_thread(output_thread)

        if process.returncode == 0:
            elapsed = int(time.time() - start_time)
            print(f"\n多光谱管线运行成功！总耗时: {elapsed // 60}分{elapsed % 60:02d}秒")
            print(f"日志文件: {log_path}")
            return True

        print(f"\n多光谱管线运行失败，返回码: {process.returncode}")
        print(f"日志文件: {log_path}")
        return False

    except Exception as e:
        logger.error(f"运行多光谱管线时发生错误: {e}")
        return False
