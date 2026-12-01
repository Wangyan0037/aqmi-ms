#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Metashape Pipeline运行器
专门用于运行pipeline_noninteract.py脚本
支持命令行参数指定照片路径、导出路径和Metashape路径
"""

import os
import sys
import subprocess
import threading
import time
import argparse
from datetime import datetime
from pathlib import Path
from typing import Optional

from aqmi.log import get_logger

logger = get_logger(__name__)

DEFAULT_PIPELINE_TIMEOUT_SECONDS = 240 * 60 * 60
UNLIMITED_TIMEOUT_IMAGE_THRESHOLD = 10000
IMAGE_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".tif",
    ".tiff",
    ".bmp",
    ".raw",
    ".cr2",
    ".nef",
    ".arw",
)


class MetashapePipelineRunner:
    """Metashape Pipeline运行器"""

    def __init__(self, metashape_path=None):
        """
        初始化运行器

        Args:
            metashape_path: Metashape.exe的路径，如果为None则自动检测
        """
        self.metashape_path = metashape_path or self._find_metashape()
        self.scripts_dir = Path(__file__).parent
        self.logs_dir = Path(__file__).parent / "logs"

        # 确保日志目录存在
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def _find_metashape(self):
        """自动查找Metashape安装路径"""
        possible_paths = [
            r"C:\Program Files\Agisoft\Metashape Pro\metashape.exe",
            r"C:\Program Files\Agisoft\Metashape\metashape.exe",
            r"C:\Program Files (x86)\Agisoft\Metashape Pro\metashape.exe",
            r"C:\Program Files (x86)\Agisoft\Metashape\metashape.exe"
        ]

        import os

        for path in possible_paths:
            if os.path.exists(path):
                print(f"找到Metashape: {path}")
                return path

        metashape_software_path = os.environ.get('METASHAPE_SOFTWARE_PATH')

        if metashape_software_path and os.path.exists(metashape_software_path):
            return metashape_software_path

        from aqmi.config import Config

        metashape_software_path = Config.get_config().metashape_software_path

        if os.path.exists(metashape_software_path):
            return metashape_software_path

        print("未找到Metashape安装，请手动指定路径")
        return None

    def _get_script_path(self, script_name):
        """获取脚本的完整路径"""
        script_path = self.scripts_dir / script_name
        if not script_path.exists():
            raise FileNotFoundError(f"脚本不存在: {script_path}")
        return script_path

    def _create_log_file(self, script_name):
        """创建日志文件"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_filename = f"{script_name.replace('.py', '')}_{timestamp}.log"
        log_path = self.logs_dir / log_filename
        return log_path

    def _count_image_files(self, photos_folder):
        image_count = 0
        for _, _, files in os.walk(photos_folder):
            for file in files:
                if file.lower().endswith(IMAGE_EXTENSIONS):
                    image_count += 1
        return image_count

    def _resolve_timeout(self, photos_folder, timeout):
        image_count = self._count_image_files(photos_folder)
        if image_count > UNLIMITED_TIMEOUT_IMAGE_THRESHOLD:
            return image_count, None

        if timeout is None or timeout <= 0:
            return image_count, None

        return image_count, timeout

    @staticmethod
    def _format_timeout(timeout):
        return "不限制" if timeout is None else f"{timeout}秒"

    @staticmethod
    def _stream_process_output(process, log_file, filter_output=True):
        from aqmi.utils.metashape_output import is_spam_line, prepare_console_safe_print

        prepare_console_safe_print()
        try:
            for line in process.stdout:
                log_file.write(line)
                log_file.flush()
                if not filter_output or not is_spam_line(line):
                    print(line.rstrip())
        except Exception as e:
            print(f"读取输出时出错: {e}")

    @staticmethod
    def _join_output_thread(output_thread, timeout=30):
        output_thread.join(timeout=timeout)
        if output_thread.is_alive():
            print("Pipeline日志线程仍在等待输出，跳过继续收尾")

    def run_pipeline(
        self,
        photos_folder,
        export_path=None,
        timeout=DEFAULT_PIPELINE_TIMEOUT_SECONDS,
        report_project_name=None,
        metashape_language=None,
        resume_project=None,
        extract_path=None,
        match_downscale=None,
        depth_downscale=None,
        dem_max_resolution=None,
        ortho_max_resolution=None,
        workitem_size_cameras=None,
        refine_seamlines=None,
        export_epsg=None,
        verbose=False,
    ):
        """
        运行pipeline脚本

        Args:
            photos_folder: 照片文件夹路径
            export_path: 导出路径（可选）
            timeout: 超时时间（秒，默认864000秒=240小时；None或<=0表示不限制）
            resume_project: 断点恢复工程路径（可选）
            extract_path: 提取影像输出路径（可选，缺省不生成提取影像）
            match_downscale/depth_downscale/dem_max_resolution/ortho_max_resolution:
                分辨率档位（可选，缺省走管线默认）
            workitem_size_cameras: 匹配/深度图单任务相机数上限（可选, Metashape 2.1+）
            refine_seamlines: 拼接线优化; None=走管线默认(开), True/False 显式控制
            export_epsg: 导出重投影（可选）; 'cgcs2000'=自动选 CGCS2000 三度带,
                'wgs84'/'utm'=自动选 WGS84 UTM 带, 数字=显式 EPSG
            verbose: True 时不过滤Metashape内部日志 (默认过滤逐相机刷屏行)

        Returns:
            bool: 是否成功运行
        """
        if not self.metashape_path:
            print("Metashape路径未设置")
            return False

        try:
            # 获取pipeline脚本路径
            script_name = "pipeline_noninteract.py"
            script_path = self._get_script_path(script_name)

            # 创建日志文件
            log_path = self._create_log_file(
                f"pipeline_{Path(photos_folder).name}")

            # 构建命令参数
            cmd_args = [photos_folder]
            if export_path:
                cmd_args.extend(["--export-path", export_path])
            if report_project_name:
                cmd_args.extend(["--report-project-name", report_project_name])
            if metashape_language:
                cmd_args.extend(["--metashape-language", metashape_language])
            if resume_project:
                cmd_args.extend(["--resume-project", resume_project])
            if extract_path:
                cmd_args.extend(["--extract-output", extract_path])
            if match_downscale is not None:
                cmd_args.extend(["--match-downscale", str(match_downscale)])
            if depth_downscale is not None:
                cmd_args.extend(["--depth-downscale", str(depth_downscale)])
            if dem_max_resolution is not None:
                cmd_args.extend(["--dem-max-resolution", str(dem_max_resolution)])
            if ortho_max_resolution is not None:
                cmd_args.extend(["--ortho-max-resolution", str(ortho_max_resolution)])
            if workitem_size_cameras is not None:
                cmd_args.extend(["--workitem-size-cameras", str(workitem_size_cameras)])
            if refine_seamlines is True:
                cmd_args.append("--refine-seamlines")
            elif refine_seamlines is False:
                cmd_args.append("--no-refine-seamlines")
            if export_epsg:
                cmd_args.extend(["--epsg", str(export_epsg)])

            # 构建完整命令
            cmd = [self.metashape_path, "-r", str(script_path)] + cmd_args
            image_count, effective_timeout = self._resolve_timeout(photos_folder, timeout)

            print(f"正在运行Pipeline脚本: {script_name}")
            print(f"照片文件夹: {photos_folder}")
            print(f"导出路径: {export_path or '默认路径'}")
            print(f"脚本路径: {script_path}")
            print(f"日志文件: {log_path}")
            print(f"照片数量: {image_count}")
            print(f"超时时间: {self._format_timeout(effective_timeout)}")
            print(f"命令: {' '.join(cmd)}")
            print("-" * 50)

            # 运行脚本
            start_time = time.time()

            with open(log_path, 'w', encoding='utf-8') as log_file:
                log_file.write(f"Pipeline运行日志 - {datetime.now()}\n")
                log_file.write(f"照片文件夹: {photos_folder}\n")
                log_file.write(f"导出路径: {export_path or '默认路径'}\n")
                log_file.write(f"Metashape语言: {metashape_language or '脚本默认'}\n")
                log_file.write(f"照片数量: {image_count}\n")
                log_file.write(f"超时时间: {self._format_timeout(effective_timeout)}\n")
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
                    encoding='utf-8',
                    errors='replace',
                )

                output_thread = threading.Thread(
                    target=self._stream_process_output,
                    args=(process, log_file, not verbose),
                    daemon=True,
                )
                output_thread.start()

                # 等待进程完成
                try:
                    process.wait(timeout=effective_timeout)
                except subprocess.TimeoutExpired:
                    print(f"Pipeline运行超时 ({effective_timeout}秒)，强制终止...")
                    process.terminate()
                    try:
                        process.wait(timeout=30)  # 等待30秒让进程正常退出
                    except subprocess.TimeoutExpired:
                        process.kill()  # 强制杀死进程
                        try:
                            process.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            print("Pipeline进程强制终止后仍未退出")
                    return False
                finally:
                    self._join_output_thread(output_thread)

                # 检查运行结果
                if process.returncode == 0:
                    elapsed = time.time() - start_time
                    minutes = int(elapsed // 60)
                    seconds = int(elapsed % 60)
                    if minutes > 0:
                        final_time = f"{minutes}分{seconds:02d}秒"
                    else:
                        final_time = f"{seconds}秒"

                    print(f"\nPipeline运行成功！总耗时: {final_time}")
                    print(f"日志文件: {log_path}")
                    return True
                else:
                    print(f"\nPipeline运行失败，返回码: {process.returncode}")
                    print(f"日志文件: {log_path}")
                    return False

        except Exception as e:
            print(f"运行Pipeline时发生错误: {str(e)}")
            return False


def process(
    photos_folder: str,
    export_path: str,
    timeout=DEFAULT_PIPELINE_TIMEOUT_SECONDS,
    metashape_path: Optional[str] = None,
    report_project_name: Optional[str] = None,
    metashape_language: Optional[str] = None,
    resume_project: Optional[str] = None,
    extract_path: Optional[str] = None,
    match_downscale: Optional[int] = None,
    depth_downscale: Optional[int] = None,
    dem_max_resolution: Optional[float] = None,
    ortho_max_resolution: Optional[float] = None,
    workitem_size_cameras: Optional[int] = None,
    refine_seamlines: Optional[bool] = None,
    export_epsg: Optional[str] = None,
    verbose: bool = False,
):

    # 创建运行器
    runner = MetashapePipelineRunner(metashape_path)

    if not runner.metashape_path:
        logger.error("无法找到Metashape，请使用 --metashape-path 参数指定路径")
        return 1

    # 检查照片文件夹
    if not os.path.exists(photos_folder):
        logger.error(f"照片文件夹不存在: {photos_folder}")
        return 1

    # 运行pipeline
    success = runner.run_pipeline(
        photos_folder,
        export_path,
        timeout=timeout,
        report_project_name=report_project_name,
        metashape_language=metashape_language,
        resume_project=resume_project,
        extract_path=extract_path,
        match_downscale=match_downscale,
        depth_downscale=depth_downscale,
        dem_max_resolution=dem_max_resolution,
        ortho_max_resolution=ortho_max_resolution,
        workitem_size_cameras=workitem_size_cameras,
        refine_seamlines=refine_seamlines,
        export_epsg=export_epsg,
        verbose=verbose,
    )
    return True if success else False
