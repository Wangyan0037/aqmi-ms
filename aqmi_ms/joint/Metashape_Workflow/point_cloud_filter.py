#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
密集点云质量过滤与 DSM 异常值剔除

针对多光谱正射纠正中的非线性几何变形问题，
对密集点云进行统计异常值过滤和地面分类，
确保 DEM 质量，消除会导致正射纠正变形的异常高点。

兼容 Metashape 2.x API（使用 PointCloud.Reader 和 point_count）。
"""

import Metashape


def _get_point_count(point_cloud):
    """获取密集点云的点数，兼容 Metashape 1.x 和 2.x API。

    Metashape 2.x: point_cloud.point_count
    Metashape 1.x: len(point_cloud.points)
    """
    # 2.x API
    if hasattr(point_cloud, 'point_count'):
        try:
            return point_cloud.point_count
        except Exception:
            pass
    # 1.x API fallback
    try:
        return len(point_cloud.points)
    except Exception:
        pass
    # 尝试直接 len()
    try:
        return len(point_cloud)
    except Exception:
        return None


def _count_classified_points(point_cloud, target_class=2):
    """统计指定类别的点数。

    Args:
        point_cloud: Metashape.PointCloud
        target_class: 分类编号（2 = Ground）

    Returns:
        int: 点数
    """
    count = 0
    try:
        reader = Metashape.PointCloud.Reader()
        reader.open(point_cloud)
        step = 100000
        points_batch = reader.read(step)
        while len(points_batch) > 0:
            for point in points_batch:
                try:
                    if point.classification == target_class:
                        count += 1
                except Exception:
                    continue
            points_batch = reader.read(step)
        # Metashape 2.x: Reader resources are auto-released
        reader = None
    except Exception:
        return None
    return count


def _get_elevation_stats(point_cloud):
    """获取密集点云的高程统计信息。

    使用 PointCloud.Reader 分批读取点坐标，
    计算高程的 min, max, median, MAD 等统计量。

    Returns:
        dict or None
    """
    elevations = []
    try:
        reader = Metashape.PointCloud.Reader()
        reader.open(point_cloud)
        step = 100000
        points_batch = reader.read(step)
        while len(points_batch) > 0:
            for point in points_batch:
                try:
                    pos = point.position
                    if pos is not None:
                        elevations.append(float(pos.z))
                except Exception:
                    continue
            points_batch = reader.read(step)
        # Metashape 2.x: Reader resources are auto-released
        reader = None
    except Exception as e:
        print(f"  高程统计读取失败: {e}")
        return None

    if len(elevations) < 10:
        return None

    import statistics
    elevations.sort()
    n = len(elevations)
    median_elev = statistics.median(elevations)
    abs_deviations = [abs(e - median_elev) for e in elevations]
    abs_deviations.sort()
    mad = statistics.median(abs_deviations)
    robust_std = mad * 1.4826

    return {
        "count": n,
        "min": elevations[0],
        "max": elevations[-1],
        "p01": elevations[max(0, int(n * 0.01))],
        "p99": elevations[min(n - 1, int(n * 0.99))],
        "median": median_elev,
        "mad": mad,
        "robust_std_est": robust_std,
    }


def classify_ground_points(chunk, max_angle=15.0, max_distance=1.0, cell_size=50.0):
    """对密集点云进行地面点分类。

    使用 Metashape 内置的渐进式形态学滤波算法。
    地面分类有助于在 DEM 生成时排除非地面点（植被、建筑等）的干扰。

    Args:
        chunk: Metashape.Chunk 对象
        max_angle: 最大地形坡度角（度）
        max_distance: 最大地面点到拟合平面的距离（米）
        cell_size: 分类网格单元大小（米）

    Returns:
        bool: 分类是否成功
    """
    try:
        if not chunk.point_cloud:
            print("  无密集点云，跳过地面点分类")
            return False

        point_count = _get_point_count(chunk.point_cloud)
        if point_count is None:
            print("  无法获取点云点数，继续尝试分类...")
        elif point_count == 0:
            print("  密集点云为空，跳过地面点分类")
            return False
        else:
            print(f"  点云总数: {point_count:,}")

        print(f"  地面分类参数: max_angle={max_angle}°, max_distance={max_distance}m, cell_size={cell_size}m")

        try:
            chunk.point_cloud.classifyGroundPoints(
                max_angle=max_angle,
                max_distance=max_distance,
                cell_size=cell_size,
            )
        except TypeError:
            # 兼容旧版 API（可能不支持 cell_size）
            chunk.point_cloud.classifyGroundPoints(
                max_angle=max_angle,
                max_distance=max_distance,
            )

        # 统计地面点比例
        if point_count and point_count > 0:
            ground_class = 2
            ground_points = _count_classified_points(chunk.point_cloud, ground_class)
            if ground_points is not None:
                ground_ratio = ground_points / point_count
                print(f"  地面点: {ground_points:,} ({ground_ratio:.1%})")

                if ground_ratio < 0.05:
                    print("  ⚠️  地面点比例过低，DEM 可能无法正确反映地形")
                elif ground_ratio > 0.95:
                    print("  ⚡ 地面点比例过高，可能未正确区分植被/建筑")
                else:
                    print("  ✓ 地面点分类完成")
            else:
                print("  ✓ 地面分类已执行（无法统计详细比例）")
        else:
            print("  ✓ 地面分类已执行")

        return True

    except Exception as e:
        print(f"  地面点分类失败（非致命错误）: {e}")
        return False


def remove_point_cloud_outliers(chunk, filter_confidence=False):
    """从密集点云中移除统计异常值。

    通过高程统计识别异常高点/低点，并设置点云过滤。
    对于多光谱数据，反射率差异可能导致某些波段产生
    虚假的匹配点，在点云中形成尖峰。

    Metashape 2.x 中密集点云的点级别过滤主要通过
    classifyGroundPoints 和 DEM 构建时的类别选择来实现。
    本函数主要提供诊断信息。

    Args:
        chunk: Metashape.Chunk 对象
        filter_confidence: 是否按点置信度过滤（2.x中通过深度图滤波已处理）

    Returns:
        int: 点云总数，-1 表示失败
    """
    try:
        if not chunk.point_cloud:
            print("  无密集点云，跳过异常值检查")
            return -1

        point_count = _get_point_count(chunk.point_cloud)
        if point_count is None or point_count == 0:
            print("  无法获取点云点数")
            return -1

        print(f"  密集点云总数: {point_count:,}")

        # 获取高程统计信息
        stats = _get_elevation_stats(chunk.point_cloud)
        if stats is None:
            print("  无法获取高程统计，跳过异常值分析")
            return point_count

        print(f"  高程范围: [{stats['min']:.2f}m, {stats['max']:.2f}m]")
        print(f"  高程中位数: {stats['median']:.2f}m")
        print(f"  1%分位: {stats['p01']:.2f}m, 99%分位: {stats['p99']:.2f}m")
        print(f"  MAD: {stats['mad']:.2f}m, 稳健σ: {stats['robust_std_est']:.2f}m")

        # 检查高程范围是否异常
        elev_range = stats['max'] - stats['min']
        p_range = stats['p99'] - stats['p01']

        if elev_range > 500:
            print(f"  ⚠️  高程范围过大 ({elev_range:.0f}m)，可能存在异常高点")
            print(f"  建议: 检查原始数据是否有飞行物或反射伪影")
        elif elev_range > 200:
            print(f"  ⚡ 高程范围较大 ({elev_range:.0f}m)，请确认地形起伏是否合理")

        # 检查是否存在明显的异常高点（P99到max的差距远大于整体范围）
        if p_range > 0:
            tail_range = stats['max'] - stats['p99']
            if tail_range > p_range * 0.3:
                print(f"  ⚠️  检测到可能的异常高点: P99-P100范围 ({tail_range:.1f}m) "
                      f"占P01-P99范围 ({p_range:.1f}m) 的 {tail_range/p_range:.0%}")
                print(f"  建议: 使用地面点分类后构建DEM来排除这些异常点")

        print(f"  ✓ 点云异常值诊断完成")
        return point_count

    except Exception as e:
        print(f"  点云异常值分析失败（非致命）: {e}")
        return -1


def filter_dense_cloud_for_dem(chunk, classify_ground=True, remove_outliers=True,
                               filter_confidence=True, max_angle=15.0,
                               max_distance=1.0, cell_size=50.0):
    """对密集点云执行完整的 DEM 前质量过滤流程。

    这是推荐的主入口函数，集成了地面分类和异常值诊断两个步骤。
    在 buildDem 之前调用此函数可以显著提高 DSM 质量，
    减少正射纠正中因 DSM 异常高点导致的几何变形。

    处理顺序：
    1. 高程统计与异常值诊断
    2. 地面点分类（区分地面与非地面，便于 DEM 使用地面点）

    Args:
        chunk: Metashape.Chunk 对象
        classify_ground: 是否执行地面点分类
        remove_outliers: 是否执行异常值诊断
        filter_confidence: 是否过滤低置信度点（2.x中通过深度图滤波处理）
        max_angle: 地面分类最大坡度角（度）
        max_distance: 地面分类最大距离（米）
        cell_size: 地面分类网格大小（米）

    Returns:
        bool: 过滤是否成功
    """
    try:
        if not chunk.point_cloud:
            print("错误: 没有密集点云，无法执行过滤")
            return False

        point_count = _get_point_count(chunk.point_cloud)
        count_str = f"{point_count:,}" if point_count else "未知"
        print(f"\n{'=' * 40}")
        print(f"[DSM质量过滤] 密集点云点数: {count_str}")
        print(f"{'=' * 40}")

        success = True

        # Step 1: 异常值诊断
        if remove_outliers:
            print("\n--- 步骤 1: 高程异常值诊断 ---")
            result = remove_point_cloud_outliers(chunk, filter_confidence=filter_confidence)
            if result < 0:
                print("  异常值诊断未完全成功，继续后续步骤")

        # Step 2: 地面点分类
        if classify_ground:
            print("\n--- 步骤 2: 地面点分类 ---")
            if not classify_ground_points(chunk, max_angle=max_angle, max_distance=max_distance, cell_size=cell_size):
                print("  地面点分类未成功，DEM 将使用全部点云")
                success = False

        print(f"\nDSM质量过滤完成")
        print(f"{'=' * 40}\n")

        return success

    except Exception as e:
        print(f"点云过滤流程失败: {e}")
        return False
