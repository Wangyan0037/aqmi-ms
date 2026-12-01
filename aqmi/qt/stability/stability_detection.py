from datetime import datetime
import os
from typing import Optional

from aqmi.log import get_logger
from aqmi.qt.stability.height_consistance import HeightConsistencyDetector, extract_exif_from_photos, save_exif_to_csv

logger = get_logger(__name__)


def process_detection(photo_folder, output_dir: Optional[str]):
    # 检查照片文件夹是否存在
    if not os.path.exists(photo_folder):
        logger.error(f"错误: 照片文件夹不存在: {photo_folder}")
        return

    logger.debug("从照片文件夹进行行高稳定性检测...")

    # 步骤1: 提取EXIF信息
    logger.debug("\n步骤1: 提取照片EXIF信息...")
    exif_df = extract_exif_from_photos(photo_folder)

    if exif_df.empty:
        logger.error("无法提取EXIF信息，检测终止")
        return

    # 步骤2: 保存EXIF数据到CSV

    try:
        csv_path = None
        if output_dir:
            csv_path = os.path.join(
                output_dir, f"exif_data_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv")

        save_exif_to_csv(exif_df, csv_path)
    except Exception:
        logger.error("保存EXIF数据失败，检测终止")
        return

    # 步骤3: 进行行高稳定性检测
    logger.debug("\n步骤3: 进行行高稳定性检测...")

    detector = HeightConsistencyDetector()

    if output_dir is None:
        output_path = "height_report.txt"
    else:
        output_path = os.path.join(output_dir, "height_report.txt")

    return detector.run_detection(csv_path, output_path)
