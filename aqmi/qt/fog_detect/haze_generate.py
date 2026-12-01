#!/usr/bin/env python3
"""
快速航片加雾工具 - 批量处理版本
支持文件夹批量处理，自动检测子文件夹，随机雾效果参数
"""

from aqmi.log import get_logger
from aqmi.qt.fog_detect.single_image_haze import SingleImageHaze
import sys
import os
import random
import time
from pathlib import Path

logger = get_logger(__name__)


def get_image_files(folder_path):
    """
    递归获取文件夹及子文件夹中的所有图像文件

    Args:
        folder_path: 文件夹路径

    Returns:
        list: 图像文件路径列表
    """
    image_extensions = ['.jpg', '.jpeg', '.png', '.tiff', '.tif', '.bmp']
    image_files = []

    folder_path = Path(folder_path)

    # 递归搜索所有图像文件
    for ext in image_extensions:
        # 搜索当前文件夹和所有子文件夹
        pattern = f"**/*{ext}"
        files = folder_path.glob(pattern)
        for file in files:
            image_files.append(str(file))

        # 也搜索大写扩展名
        pattern = f"**/*{ext.upper()}"
        files = folder_path.glob(pattern)
        for file in files:
            image_files.append(str(file))

    return sorted(list(set(image_files)))  # 去重并排序


def generate_random_params():
    """
    生成随机雾效果参数

    Returns:
        tuple: (beta, intensity, depth_type)
    """
    # 雾浓度 0-80 随机
    beta = random.randint(0, 80)

    # 雾强度 0-200 随机
    intensity = random.randint(0, 200)

    # 深度图类型随机
    depth_types = ["gradient", "center", "uniform", "random", "radial"]
    depth_type = random.choice(depth_types)

    return beta, intensity, depth_type


def quick_haze_single(image_path, beta=50, intensity=180, depth_type="uniform", output_path=None):
    """
    快速生成单张图像的雾效果

    Args:
        image_path: 输入图像路径
        beta: 雾浓度 (0-200, 默认50)
        intensity: 雾强度 (0-255, 默认180)
        depth_type: 深度类型 ("gradient", "center", "uniform", "random", "radial")
        output_path: 输出文件路径
    """
    try:
        # 创建雾生成器
        haze_gen = SingleImageHaze()

        # 设置参数
        haze_gen.set_parameters(beta=beta, haze_intensity=intensity)

        # 加载图像
        if not haze_gen.load_image(image_path):
            return False

        # 生成输出文件名 - 保持原始文件名
        if output_path is None:
            output_path = os.path.basename(image_path)

        # 生成雾效果
        haze_image, depth_map, alpha_map = haze_gen.generate_haze_effect(
            depth_type, output_path)

        return True

    except Exception as e:
        logger.error(f"❌ 处理失败 {os.path.basename(image_path)}: {e}")
        return False


def batch_haze_folder(input_folder, output_folder, use_random_params=True):
    """
    批量处理文件夹中的图像，添加雾效果

    Args:
        input_folder: 输入文件夹路径
        output_folder: 输出文件夹路径  
        use_random_params: 是否使用随机参数
    """
    # 检查输入文件夹
    if not os.path.exists(input_folder):
        logger.error(f"❌ 输入文件夹不存在: {input_folder}")
        return

    # 创建输出文件夹
    os.makedirs(output_folder, exist_ok=True)

    # 获取所有图像文件
    logger.info(f"🔍 搜索图像文件: {input_folder}")
    image_files = get_image_files(input_folder)

    if not image_files:
        logger.error("❌ 未找到图像文件")
        return

    logger.info(f"📁 找到 {len(image_files)} 个图像文件")
    logger.info(f"📂 输出文件夹: {output_folder}")
    logger.info(f"🎲 使用随机参数: {'是' if use_random_params else '否'}")
    logger.info("=" * 60)

    success_count = 0
    start_time = time.time()

    for i, image_path in enumerate(image_files, 1):
        # 计算相对路径，保持文件夹结构
        rel_path = os.path.relpath(image_path, input_folder)
        output_dir = os.path.join(output_folder, os.path.dirname(rel_path))
        os.makedirs(output_dir, exist_ok=True)

        # 生成参数
        if use_random_params:
            beta, intensity, depth_type = generate_random_params()
        else:
            beta, intensity, depth_type = 50, 180, "uniform"

        # 生成输出文件名 - 保持原始文件名
        output_filename = os.path.basename(image_path)
        output_path = os.path.join(output_dir, output_filename)

        # 处理图像
        logger.info(
            f"[{i:3d}/{len(image_files)}] 处理: {os.path.basename(image_path)}")
        logger.info(
            f"         参数: β={beta:2d}, 强度={intensity:3d}, 深度={depth_type}")

        if quick_haze_single(image_path, beta, intensity, depth_type, output_path):
            success_count += 1
            logger.info(f"         ✓ 保存: {output_filename}")
        else:
            logger.error(f"         ❌ 失败")

    # 统计结果
    elapsed_time = time.time() - start_time
    logger.info("=" * 60)
    logger.info(f"📊 处理完成！")
    logger.info(f"   成功: {success_count} / {len(image_files)}")
    logger.info(f"   耗时: {elapsed_time:.1f} 秒")
    logger.info(f"   平均: {elapsed_time/len(image_files):.1f} 秒/张")


def main():
    """主函数 - 支持单张图像和批量文件夹处理"""
    print("🌫️  快速航片加雾工具 - 批量处理版本")
    print("=" * 60)

    # 命令行参数处理
    if len(sys.argv) >= 3:
        input_path = sys.argv[1]
        output_path = sys.argv[2]
        use_random = len(sys.argv) > 3 and sys.argv[3].lower() in [
            'true', '1', 'yes', 'random']
    else:
        # 交互式输入
        print("请选择处理模式:")
        print("1. 单张图像处理")
        print("2. 批量文件夹处理")

        mode = input("请选择模式 (1-2, 默认 2): ").strip()

        if mode == "1":
            # 单张图像模式
            input_path = input("请输入图像路径: ").strip()
            if not os.path.exists(input_path):
                print(f"❌ 文件不存在: {input_path}")
                return

            # 生成随机参数
            beta, intensity, depth_type = generate_random_params()
            print(f"🎲 使用随机参数: β={beta}, 强度={intensity}, 深度={depth_type}")

            success = quick_haze_single(
                input_path, beta, intensity, depth_type)
            if success:
                print("✓ 处理完成！")
            return
        else:
            # 批量文件夹模式
            input_path = input("请输入图像文件夹路径: ").strip()
            output_path = input("请输入输出文件夹路径: ").strip()

            random_choice = input("是否使用随机参数? (y/n, 默认 y): ").strip().lower()
            use_random = random_choice != 'n'

    # 检查输入路径
    if not os.path.exists(input_path):
        print(f"❌ 输入路径不存在: {input_path}")
        return

    # 判断是文件还是文件夹
    if os.path.isfile(input_path):
        # 单张图像处理
        print(f"📄 处理单张图像: {input_path}")

        # 生成随机参数
        beta, intensity, depth_type = generate_random_params()
        print(f"🎲 使用随机参数: β={beta}, 强度={intensity}, 深度={depth_type}")

        success = quick_haze_single(input_path, beta, intensity, depth_type)
        if success:
            print("✓ 处理完成！")
    else:
        # 批量文件夹处理
        print(f"📁 批量处理文件夹: {input_path}")
        batch_haze_folder(input_path, output_path, use_random)

    print("\n💡 提示:")
    print("- 雾浓度范围: 0-80 (β参数)")
    print("- 雾强度范围: 0-200")
    print("- 深度图类型: gradient, center, uniform, random, radial")
    print("- 使用方法: python quick_haze.py <输入路径> <输出路径> [random]")


def quick_haze_batch_simple(input_folder, output_folder):
    """
    简单的批量处理接口，使用随机参数

    Args:
        input_folder: 输入文件夹
        output_folder: 输出文件夹
    """
    batch_haze_folder(input_folder, output_folder, use_random_params=True)


if __name__ == "__main__":
    main()
