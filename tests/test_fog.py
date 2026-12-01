#!/usr/bin/env python3
"""
简化版雾检测测试脚本
测试fog_detection模块的核心功能

功能特点:
- 支持命令行指定图片目录
- 自动递归搜索子文件夹中的图片（通过fog_detection模块）
- 支持多种图片格式 (jpg, jpeg, png, bmp, tiff, tif)

使用方法:
    python fog_test_simplified.py <图片目录路径>

示例:
    python fog_test_simplified.py "E:/Geotiff/DCIM/0605/DJI_202506050824_008_5CM-L"
    python fog_test_simplified.py "C:/Photos/Survey2025"
"""

import os
from aqmi.config import Config
from aqmi.qt.fog_detect.fog_detection import detect_fog_in_photos

base_path = Config.get_config().base_path
input_folder = os.path.join(base_path, 'tests', 'data', 'fog')
output_folder = os.path.join(base_path, 'tests', 'output', 'fog')

if os.path.exists(output_folder) is False:
    os.makedirs(output_folder, exist_ok=True)


def test_fog():
    try:
        success, fog_count, total_count, report_path = detect_fog_in_photos(
            str(input_folder),
            str(output_folder)
        )

        if success:
            print(f"\n✓ 检测成功!")
            print(f"  总图片数: {total_count}")
            print(f"  有雾图片: {fog_count}")
            print(f"  无雾图片: {total_count - fog_count}")
            if report_path:
                print(f"  报告路径: {report_path}")
        else:
            print("\n✗ 检测失败!")

    except Exception as e:
        print(f"\n✗ 雾检测异常: {e}")
        import traceback
        traceback.print_exc()
        return False
