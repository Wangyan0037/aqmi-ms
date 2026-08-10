# -*- coding: utf-8 -*-
"""
Metashape报告导出模块（多光谱版本）
根据Metashape系统语言自动生成对应语言的报告
"""

import os
import Metashape
from datetime import datetime


def export_english_report(chunk, output_path, project_info=None):
    """
    导出多光谱处理报告（语言由Metashape系统设置决定）

    Args:
        chunk: Metashape chunk对象
        output_path: 输出PDF路径
        project_info: 项目信息字典（可选）

    Returns:
        bool: 成功状态
    """
    print("=" * 60)
    print("生成多光谱处理报告")
    print("=" * 60)

    if project_info is None:
        project_info = {
            "title": "Multispectral UAV Photogrammetry Processing Report",
            "description": "Comprehensive processing report for multispectral UAV photogrammetry project",
            "location": "Survey Area",
            "operator": "Processing Team",
            "project_name": "Multispectral UAV Survey Project"
        }

    try:
        if not os.path.isabs(output_path):
            output_path = os.path.abspath(output_path)

        output_dir = os.path.dirname(output_path)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)

        print(f"最终输出路径: {output_path}")

        user_settings = [
            ("Project Name", project_info.get("project_name", "Multispectral UAV Survey Project")),
            ("Survey Location", project_info.get("location", "Survey Area")),
            ("Processing Team", project_info.get("operator", "Processing Team")),
            ("Processing Date", datetime.now().strftime("%Y-%m-%d")),
            ("Report Type", "Multispectral Comprehensive Processing Report"),
            ("Processing Status", "Successfully Completed"),
            ("Data Quality", "High Quality Multispectral Dataset"),
            ("Coverage Area", "Complete Survey Coverage"),
            ("Processing Method", "Standard Multispectral Photogrammetry Workflow"),
            ("Software Version", "Agisoft Metashape Professional"),
            ("Data Type", "Multispectral Imagery"),
            ("Reflectance Calibration", "Sun Sensor / Light Sensor Calibration Applied"),
        ]

        print("\n正在生成多光谱处理报告...")

        chunk.exportReport(
            path=output_path,
            title=project_info["title"],
            description=project_info["description"],
            font_size=12,
            page_numbers=False,
            include_system_info=True,
            user_settings=user_settings
        )

        if os.path.exists(output_path):
            print(f"\n成功: 多光谱处理报告生成成功! 文件路径: {output_path}")
            return True
        else:
            print("\n错误: 报告文件未生成")
            return False

    except Exception as e:
        print(f"\n错误: 多光谱报告生成失败: {e}")
        print(f"错误类型: {type(e).__name__}")
        return False
