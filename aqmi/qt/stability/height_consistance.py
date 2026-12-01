#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
行高稳定性检测脚本

功能：从EXIF CSV文件中分析行高稳定性
用途：评估航拍质量，确保行高一致性
标准：相邻照片高度差≤相对航高的1/50，航线高度差≤相对航高的1/20
"""

import pandas as pd
import numpy as np
from datetime import datetime
from pathlib import Path
import re
from typing import Dict,  Optional
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

from aqmi.log import get_logger

logger = get_logger(__name__)


class HeightConsistencyDetector:
    """行高稳定性检测器"""

    def __init__(self):
        """初始化检测器"""
        self.results = {
            "检测时间": "",
            "照片总数": 0,
            "有效照片数": 0,
            "高度数据": [],
            "统计信息": {},
            "稳定性评估": {},
            "异常检测": [],
            "航线分析": {}
        }

        # 检测标准
        self.adjacent_threshold = 1/50  # 相邻照片高度差阈值：1/50
        self.route_threshold = 1/20     # 航线高度差阈值：1/20

    def load_exif_csv(self, csv_path: str) -> pd.DataFrame:
        """
        加载EXIF CSV文件

        Args:
            csv_path: CSV文件路径

        Returns:
            pd.DataFrame: 包含EXIF数据的DataFrame
        """
        try:
            logger.info(f"正在加载EXIF数据文件: {csv_path}")

            # 读取CSV文件
            df = pd.read_csv(csv_path, encoding='utf-8-sig')

            logger.info(f"成功加载 {len(df)} 条记录")
            #logger.info(f"列名: {list(df.columns)}")

            return df

        except Exception as e:
            logger.error(f"加载CSV文件失败: {e}")
            return pd.DataFrame()

    def parse_gps_coordinates(self, gps_str: str) -> Optional[float]:
        """
        解析GPS坐标字符串，提取海拔高度

        Args:
            gps_str: GPS坐标字符串，格式：纬度:值, 经度:值, 海拔:值

        Returns:
            float: 海拔高度值，如果解析失败返回None
        """
        if pd.isna(gps_str) or gps_str is None:
            return None

        try:
            # 查找海拔部分
            if '海拔:' in gps_str:
                # 提取海拔值
                alt_match = re.search(r'海拔:([^,]+)', gps_str)
                if alt_match:
                    alt_str = alt_match.group(1).strip()

                    # 处理不同的海拔格式
                    if alt_str == 'N/A':
                        return None

                    # 如果是元组格式，如 (100, 1)
                    if alt_str.startswith('(') and alt_str.endswith(')'):
                        # 移除括号，分割数字
                        alt_str = alt_str[1:-1]
                        parts = alt_str.split(',')
                        if len(parts) == 2:
                            try:
                                numerator = float(parts[0].strip())
                                denominator = float(parts[1].strip())
                                if denominator != 0:
                                    return numerator / denominator
                            except ValueError:
                                pass

                    # 尝试直接转换为浮点数
                    try:
                        return float(alt_str)
                    except ValueError:
                        pass

            return None

        except Exception as e:
            print(f"解析GPS坐标时出错: {e}")
            return None

    def prepare_height_data(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        准备高度数据，按时间排序

        Args:
            df: 原始EXIF数据DataFrame

        Returns:
            pd.DataFrame: 包含高度和时间的数据，按时间排序
        """

        # 检查必要的列
        required_columns = ['File Path', 'DateTime', 'GPSCoordinates']
        missing_columns = [
            col for col in required_columns if col not in df.columns]

        if missing_columns:
            logger.error(f"缺少必要的列: {missing_columns}")
            return pd.DataFrame()

        # 创建高度数据DataFrame
        height_data = []

        for idx, row in df.iterrows():
            file_path = row['File Path']
            datetime_str = row['DateTime']
            gps_coords = row['GPSCoordinates']

            # 解析海拔高度
            altitude = self.parse_gps_coordinates(gps_coords)

            if altitude is not None:
                height_data.append({
                    'File Path': file_path,
                    'DateTime': datetime_str,
                    'Altitude': altitude,
                    'Index': idx
                })

        if not height_data:
            logger.error("没有找到有效的高度数据")
            return pd.DataFrame()

        # 转换为DataFrame
        height_df = pd.DataFrame(height_data)

        # 转换时间格式并排序
        try:
            # 尝试解析时间格式
            height_df['DateTime'] = pd.to_datetime(
                height_df['DateTime'], errors='coerce')

            # 按时间排序
            height_df = height_df.sort_values(
                'DateTime').reset_index(drop=True)

            logger.info(f"成功准备 {len(height_df)} 条高度数据")
            # logger.info(
            #     f"时间范围: {height_df['DateTime'].min()} 到 {height_df['DateTime'].max()}")

        except Exception as e:
            logger.error(f"时间排序失败: {e}")
            # 如果时间解析失败，按原始顺序
            logger.error("使用原始顺序进行检测")

        return height_df

    def analyze_height_consistency(self, height_df: pd.DataFrame) -> Dict:
        """
        分析高度一致性

        Args:
            height_df: 包含高度数据的DataFrame

        Returns:
            Dict: 分析结果
        """
        if len(height_df) < 2:
            return {}

        logger.info("正在分析高度一致性...")

        # 提取高度值
        altitudes = height_df['Altitude'].values

        # 基础统计
        stats = {
            "平均高度": round(np.mean(altitudes), 3),
            "中位数高度": round(np.median(altitudes), 3),
            "最高高度": round(np.max(altitudes), 3),
            "最低高度": round(np.min(altitudes), 3),
            "高度范围": round(np.max(altitudes) - np.min(altitudes), 3),
            "标准差": round(np.std(altitudes), 3)
        }

        # 计算相对航高（平均高度）
        relative_height = stats["平均高度"]

        # 相邻照片高度差分析
        adjacent_diffs = np.abs(np.diff(altitudes))
        max_adjacent_diff = np.max(adjacent_diffs)
        avg_adjacent_diff = np.mean(adjacent_diffs)

        # 检测标准
        adjacent_limit = relative_height * self.adjacent_threshold
        route_limit = relative_height * self.route_threshold

        # 相邻照片异常检测
        adjacent_anomalies = []
        for i, diff in enumerate(adjacent_diffs):
            if diff > adjacent_limit:
                adjacent_anomalies.append({
                    "照片1": height_df.iloc[i]['File Path'],
                    "照片2": height_df.iloc[i+1]['File Path'],
                    "高度差": round(diff, 3),
                    "限制值": round(adjacent_limit, 3),
                    "超出比例": round(diff / adjacent_limit, 2)
                })

        # 航线整体高度差检测
        route_height_diff = stats["高度范围"]
        route_anomaly = route_height_diff > route_limit

        # 稳定性评估
        stability = self._evaluate_stability(
            altitudes, stats, adjacent_limit, route_limit,
            max_adjacent_diff, route_height_diff
        )

        return {
            "统计信息": stats,
            "检测标准": {
                "相对航高": relative_height,
                "相邻高度差限制": round(adjacent_limit, 3),
                "航线高度差限制": round(route_limit, 3)
            },
            "相邻照片分析": {
                "最大相邻高度差": round(max_adjacent_diff, 3),
                "平均相邻高度差": round(avg_adjacent_diff, 3),
                "异常数量": len(adjacent_anomalies),
                "异常详情": adjacent_anomalies
            },
            "航线整体分析": {
                "航线高度差": round(route_height_diff, 3),
                "是否超出限制": route_anomaly,
                "超出比例": round(route_height_diff / route_limit, 2) if route_anomaly else 1.0
            },
            "稳定性评估": stability
        }

    def _evaluate_stability(self, altitudes: np.ndarray, stats: Dict,
                            adjacent_limit: float, route_limit: float,
                            max_adjacent_diff: float, route_height_diff: float) -> Dict:
        """
        评估高度稳定性

        Args:
            altitudes: 高度数组
            stats: 统计信息
            adjacent_limit: 相邻高度差限制
            route_limit: 航线高度差限制
            max_adjacent_diff: 最大相邻高度差
            route_height_diff: 航线高度差

        Returns:
            Dict: 稳定性评估结果
        """
        # 计算稳定性得分
        adjacent_score = max(
            0, 100 - (max_adjacent_diff / adjacent_limit - 1) * 50)
        route_score = max(0, 100 - (route_height_diff / route_limit - 1) * 50)

        # 综合得分
        overall_score = (adjacent_score + route_score) / 2

        # 评估等级
        if overall_score >= 90:
            stability_level = "优秀"
        elif overall_score >= 80:
            stability_level = "良好"
        elif overall_score >= 70:
            stability_level = "一般"
        elif overall_score >= 60:
            stability_level = "较差"
        else:
            stability_level = "很差"

        return {
            "稳定性等级": stability_level,
            "稳定性得分": round(overall_score, 1),
            "相邻照片得分": round(adjacent_score, 1),
            "航线整体得分": round(route_score, 1),
            "相邻照片状态": "正常" if max_adjacent_diff <= adjacent_limit else "异常",
            "航线整体状态": "正常" if route_height_diff <= route_limit else "异常"
        }

    def generate_report(self, output_path: str = None) -> str:
        """
        生成检测报告

        Args:
            output_path: 输出文件路径，如果为None则使用默认路径

        Returns:
            str: 报告文件路径
        """
        if not output_path:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_path = f"行高稳定性检测报告_{timestamp}.txt"

        try:
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write("=" * 60 + "\n")
                f.write("行高稳定性检测报告\n")
                f.write("=" * 60 + "\n\n")

                f.write(f"检测时间: {self.results['检测时间']}\n")
                f.write(f"照片总数: {self.results['照片总数']}\n")
                f.write(f"有效照片数: {self.results['有效照片数']}\n\n")

                # 检测标准
                if self.results.get('检测标准'):
                    f.write("检测标准:\n")
                    f.write("-" * 30 + "\n")
                    f.write(f"相对航高: {self.results['检测标准']['相对航高']}\n")
                    f.write(
                        f"相邻照片高度差限制: ≤ {self.results['检测标准']['相邻高度差限制']} (1/50)\n")
                    f.write(
                        f"航线高度差限制: ≤ {self.results['检测标准']['航线高度差限制']} (1/20)\n\n")

                # 统计信息
                if self.results.get('统计信息'):
                    f.write("高度统计信息:\n")
                    f.write("-" * 30 + "\n")
                    for key, value in self.results['统计信息'].items():
                        f.write(f"{key}: {value}\n")
                    f.write("\n")

                # 相邻照片分析
                if self.results.get('相邻照片分析'):
                    adjacent = self.results['相邻照片分析']
                    f.write("相邻照片分析:\n")
                    f.write("-" * 30 + "\n")
                    f.write(f"最大相邻高度差: {adjacent['最大相邻高度差']}\n")
                    f.write(f"平均相邻高度差: {adjacent['平均相邻高度差']}\n")
                    f.write(f"异常数量: {adjacent['异常数量']}\n")

                    if adjacent['异常详情']:
                        f.write("异常详情:\n")
                        for i, anomaly in enumerate(adjacent['异常详情'], 1):
                            f.write(
                                f"  {i}. {anomaly['照片1']} 与 {anomaly['照片2']}\n")
                            f.write(
                                f"     高度差: {anomaly['高度差']}, 限制: {anomaly['限制值']}\n")
                            f.write(f"     超出比例: {anomaly['超出比例']}倍\n")
                    f.write("\n")

                # 航线整体分析
                if self.results.get('航线整体分析'):
                    route = self.results['航线整体分析']
                    f.write("航线整体分析:\n")
                    f.write("-" * 30 + "\n")
                    f.write(f"航线高度差: {route['航线高度差']}\n")
                    f.write(f"状态: {'异常' if route['是否超出限制'] else '正常'}\n")
                    if route['是否超出限制']:
                        f.write(f"超出比例: {route['超出比例']}倍\n")
                    f.write("\n")

                # 稳定性评估
                if self.results.get('稳定性评估'):
                    f.write("稳定性评估:\n")
                    f.write("-" * 30 + "\n")
                    for key, value in self.results['稳定性评估'].items():
                        f.write(f"{key}: {value}\n")
                    f.write("\n")

                # 建议
                f.write("改进建议:\n")
                f.write("-" * 30 + "\n")
                self._write_recommendations(f)

            logger.info(f"检测报告已生成: {output_path}")
            return output_path

        except Exception as e:
            logger.error(f"生成报告时出错: {e}")
            return ""

    def _write_recommendations(self, file_handle):
        """写入改进建议"""
        stability = self.results.get('稳定性评估', {})
        stability_level = stability.get('稳定性等级', '未知')

        if stability_level == "优秀":
            file_handle.write("✓ 行高稳定性表现优秀，继续保持当前飞行参数\n")
        elif stability_level == "良好":
            file_handle.write("✓ 行高稳定性表现良好，可适当优化飞行参数\n")
        elif stability_level == "一般":
            file_handle.write("⚠ 行高稳定性一般，建议检查飞行控制系统\n")
        elif stability_level == "较差":
            file_handle.write("⚠ 行高稳定性较差，建议优化飞行参数和控制系统\n")
        else:
            file_handle.write(" 行高稳定性很差，需要全面检查和优化\n")

        # 具体建议
        adjacent = self.results.get('相邻照片分析', {})
        if adjacent.get('异常数量', 0) > 0:
            file_handle.write("• 相邻照片高度差过大，建议检查飞行控制系统\n")
            file_handle.write("• 优化飞行参数，减少高度波动\n")

        route = self.results.get('航线整体分析', {})
        if route.get('是否超出限制', False):
            file_handle.write("• 航线整体高度差过大，建议重新规划飞行路线\n")
            file_handle.write("• 检查气压计和GPS模块精度\n")

    def run_detection(self, csv_path: str, output_path: str = None) -> bool:
        """
        运行完整的行高稳定性检测

        Args:
            csv_path: EXIF CSV文件路径
            output_path: 输出报告路径

        Returns:
            bool: 检测是否成功
        """
        try:
            logger.info("=" * 60)
            logger.info("开始行高稳定性检测")
            logger.info("=" * 60)

            # 记录检测时间
            self.results["检测时间"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # 加载EXIF数据
            df = self.load_exif_csv(csv_path)
            if df.empty:
                logger.error("无法加载EXIF数据")
                return False

            # 准备高度数据
            height_df = self.prepare_height_data(df)
            if height_df.empty:
                logger.error("无法准备高度数据")
                return False

            # 更新结果
            self.results["照片总数"] = len(df)
            self.results["有效照片数"] = len(height_df)
            self.results["高度数据"] = height_df.to_dict('records')

            # 分析高度一致性
            analysis_result = self.analyze_height_consistency(height_df)
            self.results.update(analysis_result)

            # 生成报告
            report_path = self.generate_report(output_path)

            # 显示摘要
            self._display_summary()

            logger.info(f"\n行高稳定性检测完成！")
            logger.info(f"报告已保存到: {report_path}")

            return True

        except Exception as e:
            logger.error(f"行高稳定性检测失败: {e}")
            import traceback
            traceback.print_exc()
            return False

    def _display_summary(self):
        """显示检测摘要"""
        logger.info("\n" + "=" * 40)
        logger.info("检测摘要")
        logger.info("=" * 40)

        stats = self.results.get('统计信息', {})
        if stats:
            logger.info(f"平均高度: {stats.get('平均高度', 'N/A')}")
            logger.info(f"高度范围: {stats.get('高度范围', 'N/A')}")

        adjacent = self.results.get('相邻照片分析', {})
        if adjacent:
            logger.info(f"最大相邻高度差: {adjacent.get('最大相邻高度差', 'N/A')}")
            logger.info(f"异常数量: {adjacent.get('异常数量', 'N/A')}")

        route = self.results.get('航线整体分析', {})
        if route:
            logger.info(f"航线高度差: {route.get('航线高度差', 'N/A')}")
            logger.info(f"状态: {route.get('是否超出限制', 'N/A')}")

        stability = self.results.get('稳定性评估', {})
        if stability:
            logger.info(f"稳定性等级: {stability.get('稳定性等级', 'N/A')}")
            logger.info(f"稳定性得分: {stability.get('稳定性得分', 'N/A')}/100")


def extract_exif_from_photos(photo_folder_path: str) -> pd.DataFrame:
    """
    直接从照片文件夹提取EXIF信息

    Args:
        photo_folder_path: 照片文件夹路径

    Returns:
        pd.DataFrame: 包含EXIF数据的DataFrame
    """
    logger.info(f"正在从照片文件夹提取EXIF信息: {photo_folder_path}")

    # 支持的图片格式
    image_extensions = {'.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp'}

    # 获取所有图片文件
    image_files = []
    for ext in image_extensions:
        image_files.extend(Path(photo_folder_path).glob(f'**/*{ext}'))
        image_files.extend(Path(photo_folder_path).glob(f'**/*{ext.upper()}'))

    if not image_files:
        logger.error("未找到图片文件")
        return pd.DataFrame()

    logger.info(f"找到 {len(image_files)} 张图片")

    # 处理每张图片
    photo_data = []
    for i, image_path in enumerate(image_files):
        # if i % 100 == 0:
        #      logger.info(
        #          f"处理进度: {i}/{len(image_files)} ({i/len(image_files)*100:.1f}%)")
        try:
            # 获取EXIF信息
            exif_info = extract_single_photo_exif(image_path)

            if exif_info:
                photo_data.append(exif_info)

        except Exception as e:
            logger.error(f"处理图片 {image_path.name} 失败: {e}")
            continue

    if not photo_data:
        logger.error("没有提取到有效的EXIF数据")
        return pd.DataFrame()

    # 转换为DataFrame
    df = pd.DataFrame(photo_data)
    logger.info(f"成功提取 {len(df)} 张照片的EXIF信息")

    return df


def extract_single_photo_exif(image_path: Path) -> Optional[Dict]:
    """
    提取单张照片的EXIF信息

    Args:
        image_path: 图片文件路径

    Returns:
        Dict: EXIF信息字典，如果失败返回None
    """
    try:
        with Image.open(image_path) as img:
            exif_data = img._getexif()

            if not exif_data:
                return None

            # 提取基本信息
            exif_info = {
                'File Path': str(image_path),
                'FileName': image_path.name,
                'DateTime': '',
                'GPSCoordinates': '',
                'FocalLength': 0,
                'ImageWidth': img.width,
                'ImageHeight': img.height
            }

            # 提取EXIF标签
            for tag_id, value in exif_data.items():
                tag_name = TAGS.get(tag_id, '')

                if tag_name == 'DateTime':
                    exif_info['DateTime'] = str(value) if value else ''
                elif tag_name == 'FocalLength':
                    exif_info['FocalLength'] = convert_exif_value(value)
                elif tag_name == 'GPSInfo':
                    gps_info = extract_gps_info(value)
                    if gps_info:
                        exif_info['GPSCoordinates'] = gps_info

            return exif_info

    except Exception as e:
        logger.error(f"提取EXIF失败 {image_path.name}: {e}")
        return None


def extract_gps_info(gps_data: dict) -> str:
    """
    提取GPS信息并格式化为字符串

    Args:
        gps_data: GPS数据字典

    Returns:
        str: 格式化的GPS坐标字符串
    """
    try:
        lat = None
        lon = None
        alt = None

        for gps_tag_id, gps_value in gps_data.items():
            gps_tag_name = GPSTAGS.get(gps_tag_id, '')

            if gps_tag_name == 'GPSLatitude':
                lat = convert_gps_coordinate(gps_value)
            elif gps_tag_name == 'GPSLongitude':
                lon = convert_gps_coordinate(gps_value)
            elif gps_tag_name == 'GPSAltitude':
                alt = convert_exif_value(gps_value)

        if lat is not None and lon is not None:
            gps_str = f"纬度:{lat:.6f}, 经度:{lon:.6f}"
            if alt is not None:
                gps_str += f", 海拔:{alt:.2f}"
            return gps_str

        return "N/A"

    except Exception as e:
        logger.error(f"GPS信息提取失败: {e}")
        return "N/A"


def convert_gps_coordinate(coord_value) -> Optional[float]:
    """
    转换GPS坐标值

    Args:
        coord_value: GPS坐标值

    Returns:
        float: 转换后的坐标值，失败返回None
    """
    try:
        if isinstance(coord_value, tuple):
            if len(coord_value) == 3:  # 度分秒格式
                degrees = float(coord_value[0])
                minutes = float(coord_value[1])
                seconds = float(coord_value[2])
                return degrees + minutes/60 + seconds/3600
            elif len(coord_value) == 1:
                return float(coord_value[0])

        return float(coord_value)

    except (ValueError, TypeError):
        return None


def convert_exif_value(value) -> float:
    """
    转换EXIF值为浮点数

    Args:
        value: EXIF值

    Returns:
        float: 转换后的浮点数
    """
    try:
        if hasattr(value, 'numerator') and hasattr(value, 'denominator'):
            return float(value.numerator) / float(value.denominator)
        else:
            return float(value)
    except (ValueError, TypeError, ZeroDivisionError):
        return 0.0


def save_exif_to_csv(df: pd.DataFrame, output_path: str = None) -> str:
    """
    将EXIF数据保存为CSV文件

    Args:
        df: EXIF数据DataFrame
        output_path: 输出CSV文件路径

    Returns:
        str: 保存的CSV文件路径
    """
    if output_path is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = f"exif_data_{timestamp}.csv"

    try:
        df.to_csv(output_path, index=False, encoding='utf-8-sig')
        logger.info(f"EXIF数据已保存到: {output_path}")
        return output_path
    except Exception as e:
        logger.error(f"保存CSV文件失败: {e}")
        raise e
