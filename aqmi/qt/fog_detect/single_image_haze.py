#!/usr/bin/env python3
"""
单张图像雾效果生成工具
专门为航片等单张图像设计
Author: 改进版
Date: 2024
"""

import numpy as np
import os
import sys
from PIL import Image
import matplotlib.pyplot as plt

from aqmi.log import get_logger

logger = get_logger(__name__)


class SingleImageHaze:
    """单张图像雾效果生成器"""

    def __init__(self):
        self.image = None
        self.height = 0
        self.width = 0
        self.beta = 50  # 雾浓度参数
        self.haze_intensity = 180  # 雾强度
        self.noise_mean = 0
        self.noise_variance = 5

    def load_image(self, image_path):
        """加载图像"""
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"图像文件不存在: {image_path}")

        try:
            img = Image.open(image_path)
            # 转换为RGB格式
            if img.mode != 'RGB':
                img = img.convert('RGB')

            self.image = np.array(img, dtype=np.uint8)
            self.height, self.width = self.image.shape[0:2]
            logger.info(f"✓ 成功加载图像: {image_path}")
            logger.info(f"  图像尺寸: {self.width} x {self.height}")
            return True

        except Exception as e:
            logger.error(f"加载图像失败: {e}")
            return False

    def create_simple_depth_map(self, depth_type="uniform"):
        """
        创建简单的深度图

        Args:
            depth_type: 深度图类型
                - "uniform": 均匀深度（推荐用于航片）
                - "radial": 中心到边缘径向深度变化（适合航片）
                - "elevation": 模拟地形高程变化
                - "random": 随机深度（用于测试）
                - "gradient": 从上到下的梯度（不适合航片）
        """
        if depth_type == "uniform":
            # 均匀深度 - 最适合航片
            depth_map = np.full((self.height, self.width),
                                5.0, dtype=np.float32)

        elif depth_type == "radial":
            # 中心到边缘的径向深度变化 - 适合航片
            center_y, center_x = self.height // 2, self.width // 2
            y_coords, x_coords = np.ogrid[:self.height, :self.width]
            distances = np.sqrt((x_coords - center_x) **
                                2 + (y_coords - center_y)**2)
            max_distance = np.sqrt(center_x**2 + center_y**2)
            # 中心近，边缘远 - 模拟航片中心聚焦效果
            depth_map = 3 + (distances / max_distance) * 4  # 3-7范围

        elif depth_type == "elevation":
            # 模拟地形高程变化 - 航片特有
            # 使用简单的正弦波模拟地形起伏
            x_coords, y_coords = np.meshgrid(
                np.arange(self.width), np.arange(self.height))
            # 创建多尺度地形变化
            terrain1 = np.sin(x_coords * 2 * np.pi / self.width * 3) * 0.5
            terrain2 = np.cos(y_coords * 2 * np.pi / self.height * 2) * 0.3
            terrain3 = np.sin((x_coords + y_coords) * 2 *
                              np.pi / (self.width + self.height) * 4) * 0.2

            depth_map = 4 + terrain1 + terrain2 + terrain3  # 基础深度4，变化±1
            depth_map = np.clip(depth_map, 2, 8)  # 限制在合理范围

        elif depth_type == "gradient":
            # 从上到下的深度梯度（不推荐用于航片）
            depth_map = np.zeros((self.height, self.width), dtype=np.float32)
            for i in range(self.height):
                # 将深度值从1（近处）到10（远处）
                depth_value = 1 + (i / self.height) * 9
                depth_map[i, :] = depth_value

        elif depth_type == "random":
            # 随机深度图（用于测试）
            depth_map = np.random.uniform(
                1, 10, (self.height, self.width)).astype(np.float32)

        return depth_map

    def generate_alpha_map(self, depth_map):
        """根据深度图生成透明度图"""
        # alpha = exp(-beta * depth)
        alpha_map = np.exp(-self.beta / 100.0 * depth_map)
        return alpha_map

    def create_haze_map(self):
        """创建雾图"""
        haze_map = np.ones((self.height, self.width),
                           dtype=np.float32) * self.haze_intensity

        # 添加噪声
        if self.noise_variance > 0:
            noise = np.random.normal(
                self.noise_mean, self.noise_variance, haze_map.shape)
            haze_map = haze_map + noise

        return haze_map

    def render_haze(self, alpha_map, haze_map):
        """渲染雾效果"""
        if len(self.image.shape) == 3:
            # 彩色图像
            render_map = np.zeros(self.image.shape, dtype=np.float32)

            for channel in range(3):
                render_map[:, :, channel] = (alpha_map * self.image[:, :, channel] +
                                             (1 - alpha_map) * haze_map)
        else:
            # 灰度图像
            render_map = alpha_map * self.image + (1 - alpha_map) * haze_map

        # 确保像素值在0-255范围内
        render_map = np.clip(render_map, 0, 255)
        return render_map.astype(np.uint8)

    def generate_haze_effect(self, depth_type="gradient", output_path=None):
        """
        生成雾效果

        Args:
            depth_type: 深度图类型
            output_path: 输出文件路径
        """
        if self.image is None:
            raise ValueError("请先加载图像")

        logger.info(f"正在生成雾效果...")
        logger.info(f"  雾浓度参数 (beta): {self.beta}")
        logger.info(f"  雾强度: {self.haze_intensity}")
        logger.info(f"  深度图类型: {depth_type}")

        # 1. 创建深度图
        depth_map = self.create_simple_depth_map(depth_type)

        # 2. 生成透明度图
        alpha_map = self.generate_alpha_map(depth_map)

        # 3. 创建雾图
        haze_map = self.create_haze_map()

        # 4. 渲染雾效果
        haze_image = self.render_haze(alpha_map, haze_map)

        # 5. 保存结果
        if output_path is None:
            output_path = "output_haze.png"

        # 确保输出目录存在
        os.makedirs(os.path.dirname(output_path) if os.path.dirname(
            output_path) else '.', exist_ok=True)

        result_img = Image.fromarray(haze_image)
        result_img.save(output_path)

        logger.info(f"✓ 雾效果已保存到: {output_path}")

        return haze_image, depth_map, alpha_map

    def set_parameters(self, beta=None, haze_intensity=None, noise_variance=None):
        """设置雾效果参数"""
        if beta is not None:
            self.beta = beta
        if haze_intensity is not None:
            self.haze_intensity = haze_intensity
        if noise_variance is not None:
            self.noise_variance = noise_variance

    def preview_depth_maps(self):
        """预览不同类型的深度图"""
        if self.image is None:
            raise ValueError("请先加载图像")

        depth_types = ["uniform", "radial", "elevation", "random"]

        fig, axes = plt.subplots(2, 2, figsize=(12, 10))
        axes = axes.flatten()

        for i, depth_type in enumerate(depth_types):
            depth_map = self.create_simple_depth_map(depth_type)
            axes[i].imshow(depth_map, cmap='viridis')
            axes[i].set_title(f'深度图类型: {depth_type}\n(适合航片)' if depth_type in [
                              'uniform', 'radial', 'elevation'] else f'深度图类型: {depth_type}')
            axes[i].axis('off')

        plt.tight_layout()
        plt.savefig('aerial_depth_maps_preview.png',
                    dpi=150, bbox_inches='tight')
        plt.show()
        logger.info("航片深度图预览已保存为: aerial_depth_maps_preview.png")


def main():
    """主函数"""
    print("单张图像雾效果生成工具")
    print("=" * 50)

    # 获取输入图像路径
    if len(sys.argv) > 1:
        image_path = sys.argv[1]
    else:
        image_path = input("请输入航片路径: ").strip()

    try:
        # 创建雾生成器
        haze_generator = SingleImageHaze()

        # 加载图像
        if not haze_generator.load_image(image_path):
            return

        # 交互式参数设置
        print("\n请设置雾效果参数 (回车使用默认值):")

        beta_input = input(f"雾浓度 beta (默认 {haze_generator.beta}): ").strip()
        if beta_input:
            haze_generator.beta = int(beta_input)

        intensity_input = input(
            f"雾强度 (默认 {haze_generator.haze_intensity}): ").strip()
        if intensity_input:
            haze_generator.haze_intensity = int(intensity_input)

        noise_input = input(
            f"噪声强度 (默认 {haze_generator.noise_variance}): ").strip()
        if noise_input:
            haze_generator.noise_variance = int(noise_input)

        # 选择深度图类型
        print("\n选择深度图类型 (针对航片优化):")
        print("1. uniform - 均匀深度 (推荐用于航片)")
        print("2. radial - 中心到边缘径向变化 (适合航片)")
        print("3. elevation - 模拟地形高程变化 (航片特有)")
        print("4. random - 随机效果 (测试用)")
        print("5. gradient - 从上到下渐变 (不适合航片)")

        depth_choice = input("请选择 (1-5, 默认 1): ").strip()
        depth_types = ["uniform", "radial", "elevation", "random", "gradient"]
        depth_type = depth_types[int(
            depth_choice)-1] if depth_choice in ['1', '2', '3', '4', '5'] else "uniform"

        # 输出文件名
        base_name = os.path.splitext(os.path.basename(image_path))[0]
        output_path = f"{base_name}_haze_{depth_type}.png"

        # 生成雾效果
        haze_image, depth_map, alpha_map = haze_generator.generate_haze_effect(
            depth_type, output_path)

        print(f"\n✓ 处理完成！雾化图像已保存为: {output_path}")

    except Exception as e:
        print(f"错误: {e}")


if __name__ == "__main__":
    main()
