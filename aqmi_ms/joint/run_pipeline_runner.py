#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Metashape 多光谱 Pipeline运行器
专门用于运行 pipeline_noninteract.py 脚本（多光谱版本）
支持命令行参数指定照片路径、导出路径和Metashape路径
"""

import os
import sys
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from aqmi_ms.log import get_logger

logger = get_logger(__name__)

DEFAULT_PIPELINE_TIMEOUT_SECONDS = 24 * 60 * 60
UNLIMITED_TIMEOUT_IMAGE_THRESHOLD = 10000
IMAGE_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".tif", ".tiff",
    ".bmp", ".raw", ".cr2", ".nef", ".arw", ".dng",
)


class MetashapePipelineRunner:
    """Metashape 多光谱 Pipeline运行器"""

    def __init__(self, metashape_path=None):
        """
        初始化运行器

        Args:
            metashape_path: Metashape.exe的路径，如果为None则自动检测
        """
        self.metashape_path = metashape_path or self._find_metashape()
        self.scripts_dir = Path(__file__).parent
        self.logs_dir = Path(__file__).parent.parent.parent / "logs"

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

        for path in possible_paths:
            if os.path.exists(path):
                print(f"找到Metashape: {path}")
                return path

        # 从环境变量获取
        metashape_software_path = os.environ.get('METASHAPE_SOFTWARE_PATH')
        if metashape_software_path and os.path.exists(metashape_software_path):
            return metashape_software_path

        # 从config.toml获取
        from aqmi_ms.config import Config
        metashape_software_path = Config.get_config().metashape_software_path
        if metashape_software_path and os.path.exists(metashape_software_path):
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
    def _stream_process_output(process, log_file):
        try:
            for line in process.stdout:
                log_file.write(line)
                log_file.flush()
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
        skip_calibrate_reflectance=False,
        skip_normalize_reflectance=False,
        reflectance_divisor=None,
        ms_band_indices=None,
        reference_project=None,
    ):
        """
        运行多光谱pipeline脚本

        Args:
            photos_folder: 多光谱照片文件夹路径
            export_path: 导出路径（可选）
            timeout: 超时时间（秒）
            report_project_name: 项目名称
            metashape_language: Metashape语言设置
            skip_calibrate_reflectance: 跳过反射率校准
            skip_normalize_reflectance: 跳过归一化
            reflectance_divisor: 归一化除数
            ms_band_indices: 多光谱波段索引列表（如 [1,2,3,4]）
            reference_project: 可选RGB正射项目.psx路径，用于空间对齐参考

        Returns:
            bool: 是否成功运行
        """
        if not self.metashape_path:
            print("Metashape路径未设置")
            return False

        try:
            script_name = "pipeline_noninteract.py"
            script_path = self._get_script_path(script_name)

            log_path = self._create_log_file(
                f"pipeline_ms_{Path(photos_folder).name}")

            # 构建命令参数
            cmd_args = [photos_folder]
            if export_path:
                cmd_args.extend(["--export-path", export_path])
            if report_project_name:
                cmd_args.extend(["--report-project-name", report_project_name])
            if metashape_language:
                cmd_args.extend(["--metashape-language", metashape_language])
            if skip_calibrate_reflectance:
                cmd_args.append("--skip-calibrate-reflectance")
            if skip_normalize_reflectance:
                cmd_args.append("--skip-normalize-reflectance")
            if reflectance_divisor is not None:
                cmd_args.extend(["--reflectance-divisor", str(reflectance_divisor)])
            if ms_band_indices:
                cmd_args.extend(["--ms-bands", ",".join(str(b) for b in ms_band_indices)])
            if reference_project:
                cmd_args.extend(["--reference-project", reference_project])

            # 构建完整命令
            cmd = [self.metashape_path, "-r", str(script_path)] + cmd_args
            image_count, effective_timeout = self._resolve_timeout(photos_folder, timeout)

            print(f"正在运行多光谱Pipeline脚本: {script_name}")
            print(f"多光谱照片文件夹: {photos_folder}")
            print(f"导出路径: {export_path or '默认路径'}")
            print(f"脚本路径: {script_path}")
            print(f"日志文件: {log_path}")
            print(f"照片数量: {image_count}")
            print(f"超时时间: {self._format_timeout(effective_timeout)}")
            print(f"命令: {' '.join(cmd)}")
            print("-" * 50)

            start_time = time.time()

            with open(log_path, 'w', encoding='utf-8') as log_file:
                log_file.write(f"多光谱Pipeline运行日志 - {datetime.now()}\n")
                log_file.write(f"照片文件夹: {photos_folder}\n")
                log_file.write(f"导出路径: {export_path or '默认路径'}\n")
                log_file.write(f"照片数量: {image_count}\n")
                log_file.write(f"超时时间: {self._format_timeout(effective_timeout)}\n")
                log_file.write(f"命令: {' '.join(cmd)}\n")
                log_file.write("-" * 50 + "\n")

                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    universal_newlines=True,
                    encoding='utf-8',
                    errors='replace',
                )

                output_thread = threading.Thread(
                    target=self._stream_process_output,
                    args=(process, log_file),
                    daemon=True,
                )
                output_thread.start()

                try:
                    process.wait(timeout=effective_timeout)
                except subprocess.TimeoutExpired:
                    print(f"多光谱Pipeline运行超时 ({effective_timeout}秒)，强制终止...")
                    process.terminate()
                    try:
                        process.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        try:
                            process.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            print("Pipeline进程强制终止后仍未退出")
                    return False
                finally:
                    self._join_output_thread(output_thread)

                if process.returncode == 0:
                    elapsed = time.time() - start_time
                    minutes = int(elapsed // 60)
                    seconds = int(elapsed % 60)
                    if minutes > 0:
                        final_time = f"{minutes}分{seconds:02d}秒"
                    else:
                        final_time = f"{seconds}秒"

                    print(f"\n多光谱Pipeline运行成功！总耗时: {final_time}")
                    print(f"日志文件: {log_path}")
                    return True
                else:
                    print(f"\n多光谱Pipeline运行失败，返回码: {process.returncode}")
                    print(f"日志文件: {log_path}")
                    return False

        except Exception as e:
            print(f"运行多光谱Pipeline时发生错误: {str(e)}")
            return False


def process(
    photos_folder: str,
    export_path: str,
    timeout=DEFAULT_PIPELINE_TIMEOUT_SECONDS,
    metashape_path: Optional[str] = None,
    report_project_name: Optional[str] = None,
    metashape_language: Optional[str] = None,
    skip_calibrate_reflectance: bool = False,
    skip_normalize_reflectance: bool = False,
    reflectance_divisor: Optional[int] = None,
    ms_band_indices: Optional[list] = None,
    reference_project: Optional[str] = None,
):
    """多光谱Pipeline入口函数"""

    runner = MetashapePipelineRunner(metashape_path)

    if not runner.metashape_path:
        logger.error("无法找到Metashape，请使用 --metashape-path 参数指定路径")
        return False

    if not os.path.exists(photos_folder):
        logger.error(f"多光谱照片文件夹不存在: {photos_folder}")
        return False

    success = runner.run_pipeline(
        photos_folder,
        export_path,
        timeout=timeout,
        report_project_name=report_project_name,
        metashape_language=metashape_language,
        skip_calibrate_reflectance=skip_calibrate_reflectance,
        skip_normalize_reflectance=skip_normalize_reflectance,
        reflectance_divisor=reflectance_divisor,
        ms_band_indices=ms_band_indices,
        reference_project=reference_project,
    )
    return True if success else False
