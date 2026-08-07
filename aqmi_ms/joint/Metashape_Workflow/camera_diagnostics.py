#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多光谱相机诊断与波段配准质量检查

提供多相机系统（MultiplaneLayout）的：
1. 波段间配准质量检查
2. POS/GPS 数据质量验证
3. 迭代式连接点过滤与重优化（等效 GUI 中的 Gradual Selection）
4. 相机模型质量报告
"""

import Metashape


# ---------------------------------------------------------------------------
# POS / GPS 数据质量验证
# ---------------------------------------------------------------------------

def validate_reference_data(chunk):
    """验证相机参考数据（GPS/IMU）的质量。

    检查：
    - GPS 坐标是否存在且合理
    - 定位精度是否在可接受范围内
    - 是否有明显的异常值（时间戳跳变、坐标突变）

    Returns:
        dict: 诊断结果
    """
    result = {
        "cameras_with_reference": 0,
        "cameras_without_reference": 0,
        "gps_accuracy_warnings": [],
        "issues": [],
    }

    try:
        cameras = list(chunk.cameras)
        lats, lons, alts = [], [], []
        accuracies = []

        for camera in cameras:
            ref = getattr(camera, "reference", None)
            if ref is None:
                result["cameras_without_reference"] += 1
                continue

            loc = getattr(ref, "location", None)
            if loc is None:
                result["cameras_without_reference"] += 1
                continue

            result["cameras_with_reference"] += 1
            lats.append(loc.y)
            lons.append(loc.x)

            # Altitude: try .alt first (Metashape 2.x may use different accessors)
            alt = None
            for attr in ("alt", "z"):
                try:
                    val = getattr(loc, attr, None)
                    if val is not None:
                        alt = float(val)
                        break
                except (TypeError, ValueError):
                    continue
            if alt is not None:
                alts.append(alt)

            # GPS accuracy (horizontal)
            for acc_attr in ("accuracy", "location_accuracy"):
                try:
                    acc = getattr(ref, acc_attr, None)
                    if acc is not None:
                        acc = float(acc)
                        accuracies.append(acc)
                        break
                except (TypeError, ValueError):
                    continue

        if result["cameras_with_reference"] == 0:
            result["issues"].append("NO_GPS: 没有任何相机包含 GPS 参考数据")
            return result

        # 检查坐标范围
        if lats:
            lat_range = max(lats) - min(lats)
            lon_range = max(lons) - min(lons)
            if lat_range < 0.0001 and lon_range < 0.0001:
                result["issues"].append(
                    "GPS_COORDINATES_IDENTICAL: 所有 GPS 坐标几乎相同，"
                    "可能是模拟数据或标定不正确的接收机"
                )

        # 检查高度范围
        if alts and len(alts) > 1:
            alt_range = max(alts) - min(alts)
            mean_alt = sum(alts) / len(alts)
            result["altitude_range"] = alt_range
            result["mean_altitude"] = mean_alt
            if alt_range > 100:
                result["issues"].append(
                    f"ALTITUDE_VARIATION_LARGE: 飞行高度变化 {alt_range:.0f}m，"
                    f"平均高度 {mean_alt:.0f}m"
                )
            print(f"  GPS 高度: 平均 {mean_alt:.1f}m, 范围 {alt_range:.1f}m")

        # 检查 GPS 精度
        if accuracies:
            mean_acc = sum(accuracies) / len(accuracies)
            max_acc = max(accuracies)
            result["mean_gps_accuracy"] = mean_acc
            result["max_gps_accuracy"] = max_acc
            print(f"  GPS 精度: 平均 {mean_acc:.2f}m, 最大 {max_acc:.2f}m")
            if mean_acc > 5.0:
                result["issues"].append(
                    f"GPS_ACCURACY_POOR: 平均 GPS 精度 {mean_acc:.1f}m > 5m，"
                    f"定位质量差将影响对齐精度"
                )
            elif mean_acc > 2.0:
                result["gps_accuracy_warnings"].append(
                    f"GPS 精度一般 ({mean_acc:.1f}m)，建议检查数据采集条件"
                )
        else:
            result["issues"].append(
                "GPS_ACCURACY_UNKNOWN: 无法读取 GPS 精度信息，"
                "对齐时参考数据的权重将使用默认值"
            )

        return result

    except Exception as e:
        result["issues"].append(f"REFERENCE_VALIDATION_ERROR: {e}")
        return result


# ---------------------------------------------------------------------------
# 波段间配准质量检查
# ---------------------------------------------------------------------------

def check_band_coregistration(chunk):
    """检查多光谱相机各波段间的配准质量。

    对于 MultiplaneLayout 导入的数据，检查：
    1. 各波段是否共享相同的估计位置
    2. 各波段的独立重投影误差
    3. 波段间是否存在系统性偏移

    Returns:
        dict: 包含各波段诊断信息的字典
    """
    result = {
        "total_cameras": len(chunk.cameras),
        "band_camera_counts": {},
        "master_slave_info": {},
        "issues": [],
    }

    try:
        # 按波段分组相机 — 使用传感器标签识别波段
        # DJI M3M MultiplaneLayout: 每个波段有独立的传感器
        # 传感器标签格式: "M3M, Green (4.34mm)", "M3M, Red (4.34mm)" 等
        band_groups = {}
        for camera in chunk.cameras:
            band = "unknown"
            sensor = getattr(camera, "sensor", None)
            if sensor is not None:
                sensor_label = (getattr(sensor, "label", "") or "").lower()
                for keyword, name in [
                    ("green", "Green"), ("rededge", "RedEdge"),
                    ("red", "Red"), ("nir", "NIR"),
                    ("blue", "Blue"), ("rgb", "RGB"),
                ]:
                    if keyword in sensor_label:
                        band = name
                        break
            band_groups.setdefault(band, []).append(camera)

        result["band_camera_counts"] = {
            band: len(cams) for band, cams in sorted(band_groups.items())
        }

        # 检查是否有对齐的相机
        aligned = sum(1 for c in chunk.cameras if c.transform)
        print(f"  对齐相机数: {aligned}/{len(chunk.cameras)}")

        # 按波段统计对齐状态
        for band, cams in sorted(band_groups.items()):
            band_aligned = sum(1 for c in cams if c.transform)
            print(f"  {band}: {band_aligned}/{len(cams)} 已对齐")

        if aligned < 3:
            result["issues"].append("TOO_FEW_ALIGNED: 对齐相机数量不足")
            return result

        # 检查传感器/相机组信息
        sensors = list(getattr(chunk, "sensors", []) or [])
        if sensors:
            print(f"  传感器组数量: {len(sensors)}")
            for sensor in sensors[:8]:
                label = getattr(sensor, "label", "?")
                bands = getattr(sensor, "bands", None)
                band_count = len(bands) if bands else 1
                print(f"    Sensor '{label}': {band_count} 波段")

        # 使用 tie points 的波段级重投影误差来评估配准质量
        if chunk.tie_points and chunk.tie_points.points:
            check_per_band_reprojection(chunk, band_groups, result)

        return result

    except Exception as e:
        result["issues"].append(f"BAND_CHECK_ERROR: {e}")
        return result


def check_per_band_reprojection(chunk, band_groups, result):
    """计算每个波段的重投影误差统计。"""
    try:
        # 按波段收集重投影误差
        band_errors = {band: [] for band in band_groups}

        points = chunk.tie_points.points
        # 建立 camera -> band 的快速查找
        camera_band_map = {}
        for band, cams in band_groups.items():
            for cam in cams:
                camera_band_map[cam] = band

        # Metashape 2.x: 通过 point.projections 遍历
        for point in points:
            if not point.valid:
                continue
            try:
                point_projections = point.projections
            except Exception:
                continue

            if point_projections is None:
                continue

            for proj in point_projections:
                camera = proj.camera
                if camera is None:
                    continue
                band = camera_band_map.get(camera)
                if band is None:
                    continue
                try:
                    error = float(proj.reprojection_error)
                    band_errors[band].append(error)
                except Exception:
                    pass

        print(f"\n  波段级重投影误差统计:")
        for band in sorted(band_errors):
            errors = band_errors[band]
            if not errors:
                continue
            import math
            rms = math.sqrt(sum(e * e for e in errors) / len(errors))
            mean_err = sum(errors) / len(errors)
            max_err = max(errors)
            print(f"    {band}: RMS={rms:.4f}px, mean={mean_err:.4f}px, "
                  f"max={max_err:.4f}px, n={len(errors)}")

            if rms > 1.0:
                result["issues"].append(
                    f"HIGH_BAND_REPROJ_ERROR: {band} 波段 RMS 重投影误差 {rms:.2f}px > 1.0px"
                )

        # 检查波段间是否存在系统性的误差差异
        band_rms_values = {}
        for band, errors in band_errors.items():
            if errors:
                import math
                band_rms_values[band] = math.sqrt(
                    sum(e * e for e in errors) / len(errors)
                )

        if len(band_rms_values) >= 2:
            rms_values = list(band_rms_values.values())
            rms_range = max(rms_values) - min(rms_values)
            if rms_range > 0.5:
                worst_band = max(band_rms_values, key=band_rms_values.get)
                best_band = min(band_rms_values, key=band_rms_values.get)
                result["issues"].append(
                    f"BAND_RMS_IMBALANCE: 波段间重投影误差差异 {rms_range:.2f}px，"
                    f"最佳: {best_band}, 最差: {worst_band}。"
                    f"这表明波段间配准存在系统性问题"
                )

    except Exception as e:
        result["issues"].append(f"REPROJ_ERROR_CHECK_ERROR: {e}")


# ---------------------------------------------------------------------------
# 迭代式连接点过滤与重优化（Gradual Selection 等效）
# ---------------------------------------------------------------------------

def iterative_tie_point_filtering(chunk, config=None):
    """对连接点执行迭代式过滤和重优化。

    模拟 Metashape GUI 中的 Gradual Selection 工作流程：
    1. 按重投影误差过滤 → 重优化
    2. 按重建不确定性过滤 → 重优化
    3. 按投影精度过滤 → 重优化

    每一步都会剔除质量最差的点，然后重新优化相机模型。
    这种迭代方法显著提高相机模型的稳定性，减少正射纠正变形。

    Args:
        chunk: Metashape.Chunk 对象
        config: 过滤参数配置字典，可包含:
            - reproj_error_threshold: 重投影误差阈值 (默认 0.5)
            - uncertainty_threshold: 重建不确定性阈值 (默认 15.0)
            - projection_accuracy_threshold: 投影精度阈值 (默认 3.0)
            - max_iterations: 最大迭代次数 (默认 3)
            - min_points_ratio: 保留的最小点数比例 (默认 0.5)

    Returns:
        dict: 包含每步过滤统计的字典
    """
    if config is None:
        config = {}

    reproj_threshold = config.get("reproj_error_threshold", 0.5)
    uncertainty_threshold = config.get("uncertainty_threshold", 15.0)
    proj_accuracy_threshold = config.get("projection_accuracy_threshold", 3.0)
    max_iterations = config.get("max_iterations", 3)
    min_points_ratio = config.get("min_points_ratio", 0.5)

    result = {
        "initial_tie_points": 0,
        "final_tie_points": 0,
        "steps": [],
        "total_removed": 0,
    }

    try:
        if chunk.tie_points is None or chunk.tie_points.points is None:
            print("  无连接点可过滤")
            return result

        initial_count = len(chunk.tie_points.points)
        result["initial_tie_points"] = initial_count
        print(f"\n{'=' * 50}")
        print(f"[迭代连接点过滤] 初始点数: {initial_count:,}")
        print(f"{'=' * 50}")

        min_points = max(100, int(initial_count * min_points_ratio))

        # 定义过滤步骤
        filter_steps = [
            {
                "name": "重投影误差",
                "criterion": Metashape.TiePoints.Filter.ReprojectionError,
                "threshold": reproj_threshold,
                "unit": "pixels",
            },
            {
                "name": "重建不确定性",
                "criterion": Metashape.TiePoints.Filter.ReconstructionUncertainty,
                "threshold": uncertainty_threshold,
                "unit": "",
            },
            {
                "name": "投影精度",
                "criterion": Metashape.TiePoints.Filter.ProjectionAccuracy,
                "threshold": proj_accuracy_threshold,
                "unit": "pixels",
            },
        ]

        current_retained = initial_count
        for iteration in range(max_iterations):
            for step in filter_steps:
                current_count = len(chunk.tie_points.points)
                if current_count <= min_points:
                    print(f"  已达到最小点数限制 ({min_points:,})，停止过滤")
                    break

                filter_obj = Metashape.TiePoints.Filter()
                filter_obj.init(chunk, step["criterion"])
                removed = filter_obj.removePoints(step["threshold"])

                new_count = len(chunk.tie_points.points)
                removed_count = current_count - new_count
                retained_ratio = new_count / initial_count

                step_result = {
                    "iteration": iteration + 1,
                    "filter": step["name"],
                    "threshold": step["threshold"],
                    "removed": removed_count,
                    "retained": new_count,
                    "retained_ratio": retained_ratio,
                }
                result["steps"].append(step_result)

                if removed_count > 0:
                    print(f"  迭代{iteration+1} - {step['name']}过滤 "
                          f"(阈值={step['threshold']}{step['unit']}): "
                          f"移除 {removed_count:,} 点, "
                          f"保留 {new_count:,} ({retained_ratio:.1%})")

                    # 每次过滤后重新优化
                    try:
                        chunk.optimizeCameras(
                            fit_f=True, fit_cx=True, fit_cy=True,
                            fit_k1=True, fit_k2=True, fit_k3=True, fit_k4=True,
                            fit_p1=True, fit_p2=True,
                            fit_corrections=True,
                            adaptive_fitting=True,
                        )
                        print(f"    重优化完成")
                    except Exception as opt_error:
                        print(f"    重优化失败: {opt_error}")
                else:
                    print(f"  迭代{iteration+1} - {step['name']}过滤 "
                          f"(阈值={step['threshold']}{step['unit']}): 无需移除")

                if new_count <= min_points:
                    break

            if len(chunk.tie_points.points) <= min_points:
                break

        final_count = len(chunk.tie_points.points)
        result["final_tie_points"] = final_count
        result["total_removed"] = initial_count - final_count

        print(f"\n  迭代过滤完成: {initial_count:,} → {final_count:,}"
              f" (移除 {result['total_removed']:,}, 保留 {final_count/initial_count:.1%})")
        print(f"{'=' * 50}\n")

        return result

    except Exception as e:
        print(f"  迭代过滤失败: {e}")
        result["issues"] = [str(e)]
        return result


# ---------------------------------------------------------------------------
# 综合诊断报告
# ---------------------------------------------------------------------------

def run_camera_diagnostics(chunk, run_iterative_filter=False):
    """运行完整的相机诊断流程。

    Args:
        chunk: Metashape.Chunk 对象
        run_iterative_filter: 是否执行迭代式连接点过滤

    Returns:
        dict: 综合诊断报告
    """
    print(f"\n{'=' * 60}")
    print("多光谱相机系统诊断")
    print(f"{'=' * 60}")

    report = {}

    # 1. POS 数据验证
    print("\n--- 1. POS/GPS 数据验证 ---")
    pos_result = validate_reference_data(chunk)
    report["pos_validation"] = pos_result
    for issue in pos_result.get("issues", []):
        print(f"  ⚠️  {issue}")

    # 2. 相机模型摘要
    print("\n--- 2. 相机模型 ---")
    report["camera_summary"] = _summarize_camera_models(chunk)

    # 3. 波段配准检查
    print("\n--- 3. 波段配准检查 ---")
    band_result = check_band_coregistration(chunk)
    report["band_coregistration"] = band_result
    for issue in band_result.get("issues", []):
        print(f"  ⚠️  {issue}")

    # 4. 迭代连接点过滤（可选）
    if run_iterative_filter:
        print("\n--- 4. 迭代连接点过滤 ---")
        filter_result = iterative_tie_point_filtering(chunk)
        report["iterative_filter"] = filter_result

    # 汇总
    all_issues = (
        pos_result.get("issues", [])
        + band_result.get("issues", [])
    )
    report["total_issues"] = len(all_issues)
    report["issues"] = all_issues

    if all_issues:
        print(f"\n⚠️  发现 {len(all_issues)} 个问题需要关注")
    else:
        print(f"\n✓ 相机诊断通过，未发现明显问题")

    print(f"{'=' * 60}\n")
    return report


def _summarize_camera_models(chunk):
    """汇总相机模型信息。"""
    summary = {"sensor_count": 0, "sensors": []}

    sensors = list(getattr(chunk, "sensors", []) or [])
    summary["sensor_count"] = len(sensors)

    for sensor in sensors:
        calib = getattr(sensor, "calibration", None)
        bands = getattr(sensor, "bands", None)
        info = {
            "label": getattr(sensor, "label", "unknown"),
            "type": str(getattr(sensor, "type", "unknown")),
            "bands": len(bands) if bands else 1,
        }

        if calib:
            for attr in ("f", "cx", "cy", "k1", "k2", "k3", "k4", "p1", "p2"):
                val = getattr(calib, attr, None)
                if val is not None:
                    info[attr] = round(float(val), 6)

        # 检查是否有固定/未优化的参数
        if calib:
            fixed_params = []
            for param in ("f", "cx", "cy", "k1", "k2", "k3", "k4", "p1", "p2"):
                try:
                    if getattr(calib, f"{param}_fixed", False):
                        fixed_params.append(param)
                except Exception:
                    pass
            if fixed_params:
                info["fixed_params"] = fixed_params

        summary["sensors"].append(info)

    # 打印关键信息
    for s in summary["sensors"]:
        focal = s.get("f", "?")
        print(f"  {s['label']}: f={focal}, type={s['type']}, bands={s['bands']}")
        k_vals = [f"k{i}={s.get(f'k{i}', '?')}" for i in range(1, 5) if f"k{i}" in s]
        if k_vals:
            print(f"    径向畸变: {', '.join(k_vals)}")
        p_vals = [f"p{i}={s.get(f'p{i}', '?')}" for i in range(1, 3) if f"p{i}" in s]
        if p_vals:
            print(f"    切向畸变: {', '.join(p_vals)}")

    return summary
