import math
import os
from typing import Tuple, Optional

import cv2
from PIL import Image
import numpy as np
from scipy import ndimage
import tifffile
from scipy.ndimage import label

from aqmi.utils.gdal_raster import get_dataset_shape, get_raster_band, iter_row_blocks, open_raster, read_band_array

# 允许加载超大图
Image.MAX_IMAGE_PIXELS = None


# ---------- 工具函数（地理计算） ----------


def haversine_m(pt1: Tuple[float, float], pt2: Tuple[float, float]) -> float:
    """Haversine distance in meters. pt = (lat, lon) in degrees."""
    lat1, lon1 = math.radians(pt1[0]), math.radians(pt1[1])
    lat2, lon2 = math.radians(pt2[0]), math.radians(pt2[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2)**2 + math.cos(lat1) * \
        math.cos(lat2) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    R = 6371000.0
    return R * c


def bearing_deg(pt1: Tuple[float, float], pt2: Tuple[float, float]) -> float:
    """Forward azimuth from pt1 to pt2 in degrees (0..360)."""
    lat1, lon1 = math.radians(pt1[0]), math.radians(pt1[1])
    lat2, lon2 = math.radians(pt2[0]), math.radians(pt2[1])
    dlon = lon2 - lon1
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * \
        math.cos(lat2) * math.cos(dlon)
    az = math.degrees(math.atan2(x, y))
    return (az + 360) % 360


def angle_diff(a: float, b: float) -> float:
    """最小角差，结果范围 -180..180"""
    d = (a - b + 180) % 360 - 180
    return d


def latlon_to_meters(lat: float, lon: float, ref: Tuple[float, float]) -> Tuple[float, float]:
    """纬度/经度差异到米制坐标的转换"""
    mean_lat = math.radians((ref[0] + lat) / 2.0)
    m_per_deg_lat = 111132.92 - 559.82 * \
        math.cos(2 * mean_lat) + 1.175 * math.cos(4 * mean_lat)
    m_per_deg_lon = 111412.84 * \
        math.cos(mean_lat) - 93.5 * math.cos(3 * mean_lat)

    dlat = lat - ref[0]
    dlon = lon - ref[1]

    dx_m = dlon * m_per_deg_lon
    dy_m = dlat * m_per_deg_lat
    return dx_m, dy_m


def project_along_cross(pt_ref: Tuple[float, float], pt: Tuple[float, float], azimuth_deg: float) -> Tuple[float, float]:
    """
    将 pt 投影到以 pt_ref 为原点、方位为 azimuth_deg 的坐标系上。
    返回 (along_track_m, cross_track_m) ：
      - along_track：沿航向正方向的距离（m）
      - cross_track：右侧为正的横向距离（m）
    """
    # 用平面近似：将经纬度差转换为米 (局部近似)
    # 在小范围内：dx ≈ Δlon * cos(lat) * 111320; dy ≈ Δlat * 110574
    dlat = (pt[0] - pt_ref[0])
    dlon = (pt[1] - pt_ref[1])
    mean_lat = math.radians((pt_ref[0] + pt[0]) / 2.0)
    m_per_deg_lat = 111132.92 - 559.82 * \
        math.cos(2*mean_lat) + 1.175 * math.cos(4*mean_lat)
    m_per_deg_lon = 111412.84 * \
        math.cos(mean_lat) - 93.5 * math.cos(3*mean_lat)
    dy = dlat * m_per_deg_lat
    dx = dlon * m_per_deg_lon
    # 将 dx,dy 旋转到航向坐标系
    theta = math.radians(azimuth_deg)
    along = dx * math.cos(theta) + dy * math.sin(theta)
    cross = -dx * math.sin(theta) + dy * math.cos(theta)  # 右侧为正
    return along, cross


def safe_to_float(x) -> Optional[float]:
    """兼容 IFDRational / tuple / str / float"""
    try:
        # IFDRational 有 numerator/denominator
        if hasattr(x, 'numerator') and hasattr(x, 'denominator'):
            return float(x.numerator) / float(x.denominator)
        # tuple (num, den)
        if isinstance(x, (tuple, list)) and len(x) == 2:
            return float(x[0]) / float(x[1])
        return float(x)
    except Exception:
        return None


def calc_cross_track(
    pt_ref: Tuple[float, float],
    pt: Tuple[float, float],
    azimuth_deg: float
) -> float:
    """专用于计算cross_track的封装"""
    _, cross = project_along_cross(pt_ref, pt, azimuth_deg)
    return cross

#漏洞检测
def count_transparent_regions_lowmem(image_path, alpha_threshold=5, chunk_size=2048, region_threshold=0.01):
    """
    大尺寸TIFF透明区域检测
    仅计算：
      1. 总透明像素数
      2. 每块透明占比 > region_threshold 视为有空洞
    """
    try:
        ds = open_raster(image_path)
    except Exception:
        print("无法打开文件")
        return -1

    width, height, bands = get_dataset_shape(ds)
    print(f"图像尺寸: {width}x{height}, 波段数: {bands}")

    if bands < 4:
        print("警告：图像没有Alpha通道，无法检测透明区域")
        return -1

    alpha_band = get_raster_band(ds, 4)

    total_pixels = width * height
    transparent_pixels = 0
    region_count = 0

    for y, rows in iter_row_blocks(height, chunk_size):
        alpha_chunk = read_band_array(alpha_band, 0, y, width, rows)
        transparent_mask = alpha_chunk <= alpha_threshold
        count = np.sum(transparent_mask)
        transparent_pixels += count

        # 如果当前块透明占比超过阈值，认为有明显漏洞
        if count / (width * rows) > region_threshold:
            region_count += 1

        print(f"已处理 {y}/{height} 行, 当前累计透明像素: {transparent_pixels}")

    transparent_ratio = transparent_pixels / total_pixels
    print(f"透明区域占比: {transparent_ratio:.4%}")
    print(f"检测到疑似漏洞块数: {region_count}")

    return region_count


def count_flare_regions_lowmem(image_path, brightness_threshold=240, chunk_size=2048, region_threshold=0.01):
    """
    大尺寸TIFF耀斑（高反光）检测
    检测思路：
      - 以亮度(Y)为指标，检测高亮区域（如水面反光、太阳耀斑）
      - 若某块高亮像素比例 > region_threshold，则认为该区域存在耀斑
    参数:
        image_path: 输入影像路径（需有RGB波段）
        brightness_threshold: 高亮判定阈值 (0~255)，越低检测越敏感
        chunk_size: 每次处理的行数（节省内存）
        region_threshold: 单块高亮比例阈值 (>该值认为该块有耀斑)
    返回:
        region_count: 检测到的疑似耀斑块数量
    """
    try:
        ds = open_raster(image_path)
    except Exception:
        print("无法打开文件")
        return -1

    width, height, bands = get_dataset_shape(ds)
    print(f"图像尺寸: {width}x{height}, 波段数: {bands}")

    if bands < 3:
        print("警告：图像不是RGB格式，无法检测耀斑")
        return -1

    # 读取前三个波段作为RGB
    r_band = get_raster_band(ds, 1)
    g_band = get_raster_band(ds, 2)
    b_band = get_raster_band(ds, 3)

    total_pixels = width * height
    bright_pixels = 0
    region_count = 0

    for y, rows in iter_row_blocks(height, chunk_size):
        r = read_band_array(r_band, 0, y, width, rows).astype(np.float32)
        g = read_band_array(g_band, 0, y, width, rows).astype(np.float32)
        b = read_band_array(b_band, 0, y, width, rows).astype(np.float32)

        # 计算亮度（Y分量） 公式: Y = 0.299R + 0.587G + 0.114B
        y_brightness = 0.299 * r + 0.587 * g + 0.114 * b

        # 判断高亮像素
        bright_mask = y_brightness >= brightness_threshold
        count = np.sum(bright_mask)
        bright_pixels += count

        # 块内高亮比例
        block_ratio = count / (width * rows)
        if block_ratio > region_threshold:
            region_count += 1

        print(f"已处理 {y}/{height} 行, 当前累计高亮像素: {bright_pixels}")

    bright_ratio = bright_pixels / total_pixels
    print(f"高亮区域占比: {bright_ratio:.4%}")
    print(f"检测到疑似耀斑块数: {region_count}")

    return region_count
        
