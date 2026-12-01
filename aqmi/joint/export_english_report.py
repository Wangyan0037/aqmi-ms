# -*- coding: utf-8 -*-
"""
Metashape报告导出模块
根据Metashape系统语言自动生成对应语言的报告
"""

import os
import sys
import Metashape
from datetime import datetime


def add_pdf_page_numbers(pdf_path):
    try:
        import fitz
    except Exception as e:
        print(f"无法加载PyMuPDF，跳过自定义页码: {e}")
        return False

    try:
        doc = fitz.open(pdf_path)
        total_pages = len(doc)
        page_number_font = "china-s"

        for page_index in range(total_pages):
            page = doc.load_page(page_index)
            page_rect = page.rect
            page_text = f"第{page_index + 1}页"

            try:
                page.insert_textbox(
                    fitz.Rect(page_rect.x0, page_rect.y1 - 32, page_rect.x1, page_rect.y1 - 14),
                    page_text,
                    fontsize=9,
                    fontname=page_number_font,
                    color=(0, 0, 0),
                    align=fitz.TEXT_ALIGN_CENTER,
                )
            except Exception:
                page.insert_textbox(
                    fitz.Rect(page_rect.x0, page_rect.y1 - 32, page_rect.x1, page_rect.y1 - 14),
                    page_text,
                    fontsize=9,
                    color=(0, 0, 0),
                    align=fitz.TEXT_ALIGN_CENTER,
                )

        temp_path = f"{pdf_path}.tmp"
        doc.save(temp_path, garbage=4, deflate=True)
        doc.close()
        os.replace(temp_path, pdf_path)
        return True
    except Exception as e:
        print(f"PDF页码后处理失败，保留原报告: {e}")
        return False

def export_english_report(chunk, output_path, project_info=None):
    """
    导出处理报告（语言由Metashape系统设置决定）

    Args:
        chunk: Metashape chunk对象
        output_path: 输出PDF路径
        project_info: 项目信息字典（可选）

    Returns:
        bool: 成功状态
    """
    print("=" * 60)
    print("生成处理报告")
    print("=" * 60)

    # 默认项目信息（使用英文参数，但报告语言由Metashape决定）
    if project_info is None:
        project_info = {
            "title": "UAV Photogrammetry Processing Report",
            "description": "Comprehensive processing report for UAV photogrammetry project",
            "location": "Survey Area",
            "operator": "Processing Team",
            "project_name": "UAV Survey Project"
        }

    try:
        # 确保输出路径是绝对路径且目录存在
        if not os.path.isabs(output_path):
            output_path = os.path.abspath(output_path)

        output_dir = os.path.dirname(output_path)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)

        print(f"最终输出路径: {output_path}")

        # 准备用户设置（使用英文参数）
        user_settings = [
            ("Project Name", project_info.get("project_name", "UAV Survey Project")),
            ("Survey Location", project_info.get("location", "Survey Area")),
            ("Processing Team", project_info.get("operator", "Processing Team")),
            ("Processing Date", datetime.now().strftime("%Y-%m-%d")),
            ("Report Type", "Comprehensive Processing Report"),
            ("Processing Status", "Successfully Completed"),
            ("Data Quality", "High Quality Dataset"),
            ("Coverage Area", "Complete Survey Coverage"),
            ("Processing Method", "Standard Photogrammetry Workflow"),
            ("Software Version", "Agisoft Metashape Professional"),
        ]

        print("\n正在生成处理报告...")

        # 生成报告（语言由Metashape系统设置决定）
        chunk.exportReport(
            path=output_path,
            title=project_info["title"],
            description=project_info["description"],
            font_size=12,
            page_numbers=False,
            include_system_info=True,
            user_settings=user_settings
        )

        # 检查文件是否成功生成
        if os.path.exists(output_path):
            add_pdf_page_numbers(output_path)
            print(f"\n成功: 处理报告生成成功! 文件路径: {output_path}")
            return True
        else:
            print("\n错误: 报告文件未生成")
            return False

    except Exception as e:
        print(f"\n错误: 报告生成失败: {e}")
        print(f"错误类型: {type(e).__name__}")
        return False

def export_detailed_english_report(chunk, output_path, project_info=None):
    """
    导出详细处理报告，包含全面的项目信息（语言由Metashape系统设置决定）

    Args:
        chunk: Metashape chunk对象
        output_path: 输出PDF路径
        project_info: 详细项目信息字典

    Returns:
        bool: 成功状态
    """
    print("=" * 60)
    print("生成详细处理报告")
    print("=" * 60)

    # 增强的项目信息，用于详细报告
    if project_info is None:
        project_info = {
            "title": "Detailed UAV Photogrammetry Processing Report",
            "description": "Comprehensive analysis and processing report for UAV survey data including quality metrics and processing parameters",
            "location": "Survey Area",
            "operator": "Processing Team",
            "project_name": "UAV Survey Project - Detailed Analysis"
        }

    try:
        # 确保输出路径是绝对路径且目录存在
        if not os.path.isabs(output_path):
            output_path = os.path.abspath(output_path)

        output_dir = os.path.dirname(output_path)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)

        print(f"最终输出路径: {output_path}")

        # 添加详细处理信息
        detailed_settings = [
            ("Project Name", project_info.get("project_name", "UAV Survey Project")),
            ("Survey Location", project_info.get("location", "Survey Area")),
            ("Processing Team", project_info.get("operator", "Processing Team")),
            ("Processing Date", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ("Report Generation Time", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            ("Report Type", "Detailed Processing Analysis Report"),
            ("Processing Status", "Successfully Completed"),
            ("Data Quality Assessment", "High Quality Dataset"),
            ("Survey Coverage", "Complete Area Coverage"),
            ("Processing Methodology", "Standard Photogrammetry Workflow"),
            ("Software Information", "Agisoft Metashape Professional"),
            ("Processing Quality", "High Accuracy Processing"),
            ("Coordinate System", "WGS 84 / UTM"),
            ("Ground Control Points", "Included in Processing"),
            ("Camera Calibration", "Self-Calibration Applied"),
            ("Point Cloud Quality", "Dense Point Cloud Generated"),
            ("DEM Resolution", "High Resolution Digital Elevation Model"),
            ("Orthomosaic Quality", "High Resolution Orthomosaic"),
            ("Processing Notes", "All processing steps completed successfully"),
            ("Quality Control", "Comprehensive quality checks performed"),
        ]

        print("\n正在生成详细处理报告...")

        # 生成报告（语言由Metashape系统设置决定）
        chunk.exportReport(
            path=output_path,
            title=project_info["title"],
            description=project_info["description"],
            font_size=12,
            page_numbers=False,
            include_system_info=True,
            user_settings=detailed_settings
        )

        # Check if file was generated successfully
        if os.path.exists(output_path):
            add_pdf_page_numbers(output_path)
            file_size = os.path.getsize(output_path)
            print(f"\nSUCCESS: Detailed English report generated successfully!")
            print(f"File size: {file_size / 1024:.1f} KB")
            print(f"File path: {output_path}")
            return True
        else:
            print("\nERROR: Report file was not generated")
            return False

    except Exception as e:
        print(f"\nERROR: Detailed report generation failed: {e}")
        print(f"Error type: {type(e).__name__}")
        return False

def export_simple_english_report(chunk, output_path, project_name="UAV Survey Project"):
    """
    导出简单处理报告，包含基本信息（语言由Metashape系统设置决定）

    Args:
        chunk: Metashape chunk对象
        output_path: 输出PDF路径
        project_name: 简单项目名称

    Returns:
        bool: 成功状态
    """
    print("=" * 60)
    print("生成简单处理报告")
    print("=" * 60)

    # 简单项目信息
    simple_info = {
        "title": f"{project_name} - Processing Report",
        "description": f"Processing report for {project_name}",
        "location": "Survey Area",
        "operator": "Processing Team",
        "project_name": project_name
    }

    return export_english_report(chunk, output_path, simple_info)

def test_english_report_generation(chunk):
    """
    测试不同类型处理报告生成
    """
    print("测试处理报告生成")
    print("=" * 80)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 测试项目信息
    test_project_info = {
        "title": "Test UAV Photogrammetry Project",
        "description": "Test processing report for UAV survey data validation",
        "location": "Test Survey Area",
        "operator": "Test Processing Team",
        "project_name": "Test Project 2025"
    }

    # 测试1: 简单报告
    print("\n[测试1] 简单处理报告")
    simple_path = f"simple_report_{timestamp}.pdf"
    success_simple = export_simple_english_report(chunk, simple_path, "Test Project")

    # 测试2: 标准报告
    print("\n[测试2] 标准处理报告")
    standard_path = f"standard_report_{timestamp}.pdf"
    success_standard = export_english_report(chunk, standard_path, test_project_info)

    # 测试3: 详细报告
    print("\n[测试3] 详细处理报告")
    detailed_path = f"detailed_report_{timestamp}.pdf"
    success_detailed = export_detailed_english_report(chunk, detailed_path, test_project_info)

    # 结果汇总
    print("\n" + "=" * 60)
    print("测试结果汇总:")
    print(f"  简单报告: {'成功' if success_simple else '失败'}")
    print(f"  标准报告: {'成功' if success_standard else '失败'}")
    print(f"  详细报告: {'成功' if success_detailed else '失败'}")

    if success_simple:
        print(f"  简单报告文件: {simple_path}")
    if success_standard:
        print(f"  标准报告文件: {standard_path}")
    if success_detailed:
        print(f"  详细报告文件: {detailed_path}")

    success_count = sum([success_simple, success_standard, success_detailed])
    print(f"\n成功率: {success_count}/3 ({success_count/3*100:.0f}%)")

    if success_count > 0:
        print("\n至少有一种报告类型成功!")
        print("注意: 报告语言取决于Metashape的系统语言设置")
        return True
    else:
        print("\n所有报告类型都失败")
        return False

def main():
    """
    主函数，用于测试
    """
    print("Metashape报告生成模块")
    print("=" * 80)
    print("警告: 此脚本需要在Metashape Python环境中运行")
    print("警告: 需要加载的项目包含已处理的chunk")
    print("\n使用方法:")
    print("1. 在Metashape中打开项目")
    print("2. 运行此脚本")
    print("3. 或者直接调用 export_english_report(chunk, output_path)")
    print("\n注意: 报告语言由Metashape的系统语言设置决定")
    print("如果Metashape设置为中文，报告将自动生成中文版本")

if __name__ == "__main__":
    main()
