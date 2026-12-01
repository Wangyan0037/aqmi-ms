import os
from pathlib import Path
import time
from typing import Optional
from aqmi.log import get_logger
from aqmi.qt.project.exif_extractor import AttitudeAngleExtractor
from aqmi.qt.project.report_generator import generate_report_with_analysis

logger = get_logger(__name__)


def process_folder_and_report(folder_dir: str, output_dir: Optional[str] = None):
    """
    处理文件夹内所有图像并生成分析报告。
    """

    # 检查输入文件夹是否存在
    if not os.path.exists(folder_dir):
        logger.error(f"错误: 文件夹不存在: {folder_dir}")
        return

    # 初始化姿态角提取器
    extractor = AttitudeAngleExtractor()

    # 支持的图像文件扩展名集合
    image_extensions = {'.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp'}
    image_files = []

    # 遍历文件夹及其子文件夹，收集所有支持格式的图像文件（大小写不敏感）
    for ext in image_extensions:
        image_files.extend(Path(folder_dir).glob(f'**/*{ext}'))      # 小写扩展名
        image_files.extend(Path(folder_dir).glob(
            f'**/*{ext.upper()}'))  # 大写扩展名

    # 如果未找到任何图像文件，提示并退出
    if not image_files:
        logger.error("未找到任何图像文件")
        return

    # 存储每张图像的分析结果
    results = []

    # 逐个处理图像文件
    for i, image_path in enumerate(image_files):
        # 每处理200张图像，输出一次进度
        if i % 200 == 0:
            logger.debug(f"处理进度: {i}/{len(image_files)}")

        # 提取当前图像的EXIF姿态数据
        res = extractor.extract_attitude_from_exif(str(image_path))
        results.append(res)

        # 更新统计信息
        extractor.stats['total_photos'] += 1
        # 如果提取成功且包含有效姿态数据，计数加1
        if 'error' not in res and any(k in res for k in ['Orientation', 'GPSCoord', 'attitude_data']):
            extractor.stats['photos_with_attitude'] += 1
        else:
            extractor.stats['photos_without_attitude'] += 1

    # 如果未指定输出路径，则自动生成带时间戳的默认文件名
    if not output_dir:
        output_path = f"drone_flight_analysis_report_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    else:
        output_path = os.path.join(
            output_dir, f"drone_flight_analysis_report_{time.strftime('%Y%m%d_%H%M%S')}.txt")

    # 生成综合分析报告
    generate_report_with_analysis(extractor, results, output_path)
