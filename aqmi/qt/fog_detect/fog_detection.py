#!/usr/bin/env python3
"""
雾检测模块 - 用于pipeline集成
基于HSV颜色空间特征判断图像中的雾程度
"""

import cv2
import numpy as np
import os
import time
from typing import Tuple, List
from enum import Enum
from pathlib import Path
import csv

from aqmi.log import get_logger
from aqmi.utils.image import imread_unicode

logger = get_logger(__name__)


class FogLevel(Enum):
    FOG = "fog"  # 有雾
    NO_FOG = "no_fog"  # 无雾


def detect_fog_in_photos(photo_folder_path, output_dir=None, image_files=None):
    """
    检测照片文件夹中的雾

    Args:
        photo_folder_path: 照片文件夹路径
        output_dir: 报告输出目录 (可选)
        image_files: 已有的图片文件列表 (可选，如果提供则不会重新搜索)

    Returns:
        tuple: (是否成功, 有雾图片数量, 总图片数量, 报告路径)
    """

    # 检查图片目录是否存在
    if os.path.exists(photo_folder_path) is False:
        logger.error(f"✗ 图片目录不存在: {photo_folder_path}")
        logger.error("请检查路径是否正确")
        return False

    logger.debug("\n开始雾检测...")

    try:
        # 创建检测器实例
        detector = FogDetector()

        # 获取图片文件列表
        if image_files is None:
            image_files = get_image_files(photo_folder_path)

        if not image_files:
            logger.error("未找到图片文件，跳过雾检测")
            return True, 0, 0, None

        logger.debug(f"   找到 {len(image_files)} 张图片")

        # 处理图片
        results = detector.process_images(image_files)

        if not results:
            logger.error("检测失败，跳过雾检测")
            return True, 0, 0, None

        # 统计结果
        fog_count = sum(1 for r in results if r['fog_level'] == 'fog')
        total_count = len(results)

        # 生成报告
        report_path = None
        if output_dir and results:
            os.makedirs(output_dir, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            report_path = os.path.join(
                output_dir, f"fog_detection_report_{timestamp}.txt")
            detector.generate_report(results, report_path)
            logger.debug(f"雾检测报告已保存: {os.path.basename(report_path)}")

        return True, fog_count, total_count, report_path

    except Exception as e:
        logger.error(f"雾检测失败: {str(e)}")
        return False, 0, 0, None


def get_image_files(folder_path):
    """获取文件夹中的图片文件（包括子文件夹）"""
    image_extensions = ['.jpg', '.JPG', '.jpeg',
                        '.png', '.bmp', '.tiff', '.tif']
    image_files = []

    # 使用 Path 对象进行递归搜索
    folder_path = Path(folder_path)

    # 递归搜索所有子文件夹
    for ext in image_extensions:
        # 使用单一模式搜索
        pattern = f"**/*{ext}"
        files = list(folder_path.glob(pattern))
        image_files.extend([str(f) for f in files])

    # 去重并排序
    image_files = list(set(image_files))
    return sorted(image_files)


class FogDetector:
    """简化的雾检测器类，用于pipeline集成"""

    def __init__(self):
        self.fog_level = None
        self.hsv_values = None

    def process_images(self, image_files: List[str]) -> List[dict]:
        """
        批量处理图像列表

        Args:
            image_files: 图像文件路径列表

        Returns:
            处理结果列表
        """
        if not image_files:
            return []

        print(f"\n开始批量处理...")

        results = []
        successful_count = 0
        failed_count = 0

        for i, image_path in enumerate(image_files, 1):
            try:
                # 只显示处理进度
                print(f"正在处理第 {i}/{len(image_files)} 个图像...", end='\r')

                fog_level, hsv_values = self.detect_fog(image_path)

                result = {
                    'image_path': image_path,
                    'image_name': os.path.basename(image_path),
                    'fog_level': fog_level.value,
                    'aveH': hsv_values['aveH'],
                    'aveS': hsv_values['aveS'],
                    'aveV': hsv_values['aveV']
                }

                results.append(result)
                successful_count += 1

            except Exception as e:
                print(f"\n处理第 {i} 个图像时失败: {e}")
                failed_count += 1
                continue

        # 清除进度显示行并打印汇总信息
        print("\n" + "="*50)
        print("批量处理完成!")
        print(f"总文件数: {len(image_files)}")
        print(f"成功处理: {successful_count}")
        print(f"失败处理: {failed_count}")

        # 统计各类雾程度的数量
        fog_counts = {'fog': 0, 'no_fog': 0}
        for result in results:
            fog_counts[result['fog_level']] += 1

        print(f"检测结果统计:")
        print(f"  有雾图像: {fog_counts['fog']}")
        print(f"  无雾图像: {fog_counts['no_fog']}")

        return results

    def save_results_to_csv(self, results: List[dict], csv_path: str):
        """
        将结果保存到CSV文件

        Args:
            results: 检测结果列表
            csv_path: CSV文件保存路径
        """
        if not results:
            return

        fieldnames = ['image_name', 'image_path',
                      'fog_level', 'aveH', 'aveS', 'aveV']

        with open(csv_path, 'w', newline='', encoding='utf-8') as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            for result in results:
                writer.writerow(result)

    def detect_fog(self, image_path: str) -> Tuple[FogLevel, dict]:
        """
        检测图像中的雾程度

        Args:
            image_path: 图像文件路径

        Returns:
            (fog_level, hsv_values): 雾程度和HSV值的元组
        """
        # 读取图像
        image = imread_unicode(image_path)
        if image is None:
            raise ValueError(f"无法读取图像: {image_path}")

        # 转换为HSV
        rgb_image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        hsv_image = cv2.cvtColor(rgb_image, cv2.COLOR_RGB2HSV)

        # 提取HSV特征
        aveH, aveS, aveV = self.extract_hsv_features(hsv_image)

        self.hsv_values = {
            'aveH': aveH,
            'aveS': aveS,
            'aveV': aveV
        }

        # 雾检测算法
        # 步骤5：判定条件1 - 具有特殊特征的大雾天气
        # AveH < 125 && AveS < 0.200 && AveV < 0.4800
        condition_1 = aveH < 125 and aveS < 0.200 and aveV < 0.4800

        if condition_1:
            self.fog_level = FogLevel.FOG
            return self.fog_level, self.hsv_values

        # 步骤6：判定条件2 - 非雾天判定（最终优化参数）
        # 若(AveS > 0.0920 && AveH < 200)，  # 最终调整 0.0950 -> 0.0920
        # 或若(AveS > 0.182 && AveH > 120)，  # 最终调整 0.185 -> 0.182
        # 或若0.0660 < AveS < 0.1140 && 112 < AveH < 200，  # 最终扩大范围
        # 满足上述任何一个条件，则为非雾天
        condition_2a = aveS > 0.0920 and aveH < 200
        condition_2b = aveS > 0.182 and aveH > 120
        condition_2c = 0.0660 < aveS < 0.1140 and 112 < aveH < 200

        no_fog_conditions = condition_2a or condition_2b or condition_2c

        if no_fog_conditions:
            self.fog_level = FogLevel.NO_FOG
            return self.fog_level, self.hsv_values

        # 步骤7：判定条件3 - 小雾天气判定
        # 如果不满足前两个条件，则判定为有雾
        self.fog_level = FogLevel.FOG
        return self.fog_level, self.hsv_values

    def extract_hsv_features(self, hsv_image: np.ndarray) -> Tuple[float, float, float]:
        """
        提取HSV特征

        Args:
            hsv_image: HSV格式的图像数组

        Returns:
            (aveH, aveS, aveV): HSV平均值的元组
        """
        # 将HSV值归一化到[0,1]范围
        h = hsv_image[:, :, 0] / 180.0  # H通道在OpenCV中是[0,180]
        s = hsv_image[:, :, 1] / 255.0  # S通道是[0,255]
        v = hsv_image[:, :, 2] / 255.0  # V通道是[0,255]

        # 计算平均值
        aveH = np.mean(h) * 360  # 转换回[0,360]范围
        aveS = np.mean(s)
        aveV = np.mean(v)

        return aveH, aveS, aveV

    def generate_report(self, results: List[dict], output_path: str):
        """
        生成TXT格式的检测报告

        Args:
            results: 检测结果列表
            output_path: 输出文件路径
        """
        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                # 写入标题
                f.write("=" * 60 + "\n")
                f.write("雾检测报告\n")
                f.write("=" * 60 + "\n\n")

                # 写入时间戳
                timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
                f.write(f"生成时间：{timestamp}\n\n")

                # 写入统计信息
                total_count = len(results)
                fog_count = sum(1 for r in results if r['fog_level'] == 'fog')
                no_fog_count = total_count - fog_count
                fog_ratio = (fog_count / total_count *
                             100) if total_count > 0 else 0

                f.write("统计信息：\n")
                f.write("-" * 30 + "\n")
                f.write(f"总图片数：{total_count}\n")
                f.write(f"有雾图片：{fog_count}\n")
                f.write(f"无雾图片：{no_fog_count}\n")
                f.write(f"有雾比例：{fog_ratio:.1f}%\n\n")

                # 写入详细结果
                f.write("详细检测结果：\n")
                f.write("-" * 30 + "\n")
                for i, result in enumerate(results, 1):
                    f.write(f"{i:3d}. {result['image_name']}\n")
                    f.write(f"     路径：{result['image_path']}\n")
                    f.write(f"     雾程度：{result['fog_level']}\n")
                    f.write(
                        f"     HSV值：H={result['aveH']:.2f}, S={result['aveS']:.4f}, V={result['aveV']:.4f}\n")
                    f.write("\n")

                # 写入检测算法说明
                f.write("检测算法说明：\n")
                f.write("-" * 30 + "\n")
                f.write("基于HSV颜色空间特征进行雾检测：\n")
                f.write("1. 大雾天气：AveH < 125 && AveS < 0.200 && AveV < 0.4800\n")
                f.write("2. 非雾天：满足以下任一条件：\n")
                f.write("   - AveS > 0.0920 && AveH < 200\n")
                f.write("   - AveS > 0.182 && AveH > 120\n")
                f.write("   - 0.0660 < AveS < 0.1140 && 112 < AveH < 200\n")
                f.write("3. 其他情况判定为有雾\n\n")

                f.write("=" * 60 + "\n")
                f.write("报告生成完成\n")
                f.write("=" * 60 + "\n")

            logger.info(f"TXT报告已生成: {output_path}")

        except Exception as e:
            logger.error(f"生成TXT报告失败: {str(e)}")
            raise e
