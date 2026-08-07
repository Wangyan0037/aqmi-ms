#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Metashape 多光谱数据非交互式完整流程自动化

本服务仅处理多光谱数据，输出反射率影像（Float32, 0-1范围）。
可见光波段不参与处理。主要包括以下步骤：

  1. 添加照片      - Workflow -> Add Folder 导入多光谱影像
  2. 保存工程      - 保存为 Metashape 工程文件
  3. 反射率校准    - Tools -> Calibrate Reflectance (光照传感器/太阳传感器)
  4. 照片匹配      - 寻找特征点并建立匹配关系
  5. 相机对齐      - Workflow -> Align Photos 生成相机位姿和稀疏点云
  6. 相机优化      - Tools -> Optimize Cameras 优化相机参数
  7. 建立密集点云  - Workflow -> Build Dense Cloud
  8. 建立DEM       - Workflow -> Build DEM
  9. 建立正射影像  - Workflow -> Build Orthomosaic
  10. Export reflectance - keep four multispectral bands (Band 1-4)
                     → 坐标转换 → 归一化反射率(DN/32768→0-1)

与可见光流程的主要差异:
  - 增加了"反射率校准"步骤（利用光照传感器数据）
  - After export, keep the four multispectral bands only (Band 1-4; no RGB companion bands)
  - 自动归一化反射率（DN值 → 0-1 Float32）
  - 输出单一反射率影像，不含原始DN值文件
  - 不使用图像增强（多光谱数据保持原始辐射特性）
"""

import Metashape
import gc
import os
import sys
import time

# 修复 Windows 终端中文乱码问题
if sys.platform == "win32":
    # 方案1: 通过 Windows API 设置控制台编码为 UTF-8
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleCP(65001)
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
    except Exception:
        pass

    # 方案2: 将 stdout/stderr 包装为 UTF-8
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name)
        try:
            if hasattr(stream, "buffer"):
                setattr(sys, stream_name, __import__("io").TextIOWrapper(
                    stream.buffer, encoding="utf-8", errors="replace"
                ))
        except Exception:
            pass

    # 方案3: 设置环境变量，影响子进程
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


# 确保当 Metashape 通过 `-r` 直接运行此文件时，包导入功能正常。
def ensure_project_root_on_path():
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    return project_root


ensure_project_root_on_path()

from aqmi_ms.utils.common import safe_remove_path
from aqmi_ms.config import Config

DEFAULT_METASHAPE_LANGUAGE = "zh_CN"

# 导入所有多光谱处理模块
from Metashape_Workflow.import_photos import import_photos
from Metashape_Workflow.calibrate_reflectance import calibrate_reflectance
from Metashape_Workflow.match_photos import match_photos
from Metashape_Workflow.align_cameras import align_cameras
from Metashape_Workflow.optimize_cameras import optimize_cameras
from Metashape_Workflow.build_depth_maps import build_depth_maps
from Metashape_Workflow.build_dense_cloud import build_dense_cloud
from Metashape_Workflow.build_dem import build_dem
from Metashape_Workflow.build_orthomosaic import build_orthomosaic
from Metashape_Workflow.export_orthomosaic import export_orthomosaic
from Metashape_Workflow.normalize_reflectance import normalize_reflectance_with_gdal, extract_multispectral_bands
from Metashape_Workflow.metashape_georeference import (
    get_chunk_cgcs2000_3deg_info,
    get_metashape_orthomosaic_path,
    reproject_orthomosaic_with_gdal,
)


def apply_gradual_selection(chunk, max_reprojection_error=0.5,
                          reconstruction_uncertainty_pct=10,
                          projection_accuracy_pct=10):
    """
    Filter tie points using Metashape Gradual Selection to remove outliers
    before camera optimization. This is critical for multispectral data where
    cross-band matching can produce spurious correspondences.

    The filtering uses three criteria applied sequentially:
    1. Reconstruction Uncertainty — removes points with the highest uncertainty
    2. Projection Accuracy — removes points with poor projection geometry
    3. Reprojection Error — removes points exceeding the pixel error threshold

    After filtering, the remaining tie points are more geometrically consistent,
    which prevents the bundle adjustment from being skewed by outliers.
    """
    if chunk.tie_points is None:
        print("  No tie points to filter")
        return

    points_before = len(chunk.tie_points.points)

    try:
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ReconstructionUncertainty)
        removed = f.removePoints(reconstruction_uncertainty_pct)
        print(f"  Reconstruction Uncertainty: removed {removed} points "
              f"(threshold: worst {reconstruction_uncertainty_pct}%)")
    except Exception as e:
        print(f"  Reconstruction Uncertainty filter skipped: {e}")

    try:
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ProjectionAccuracy)
        removed = f.removePoints(projection_accuracy_pct)
        print(f"  Projection Accuracy: removed {removed} points "
              f"(threshold: worst {projection_accuracy_pct}%)")
    except Exception as e:
        print(f"  Projection Accuracy filter skipped: {e}")

    try:
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
        removed = f.removePoints(max_reprojection_error)
        print(f"  Reprojection Error: removed {removed} points "
              f"(threshold: > {max_reprojection_error:.2f} px)")
    except Exception as e:
        print(f"  Reprojection Error filter skipped: {e}")

    points_after = len(chunk.tie_points.points)
    if points_before > 0:
        retention = 100.0 * points_after / points_before
        print(f"  Tie points: {points_before:,} → {points_after:,} "
              f"({retention:.1f}% retained)")


def filter_cameras_by_gps_accuracy(chunk, max_xy_accuracy=10.0, max_z_accuracy=20.0):
    """Disable cameras with poor GPS accuracy to prevent trajectory drift.

    Cameras with GPS accuracy worse than the thresholds are disabled
    (not removed) so they still contribute tie points but don't pull
    the bundle adjustment off-target.
    """
    disabled = 0
    for camera in chunk.cameras:
        if not camera.reference.location:
            continue
        try:
            acc = camera.reference.location_accuracy
            if acc is None:
                continue
            acc_x = float(acc.x) if hasattr(acc, 'x') else float(acc[0])
            acc_y = float(acc.y) if hasattr(acc, 'y') else float(acc[1])
            acc_z = float(acc.z) if hasattr(acc, 'z') else float(acc[2])
        except (TypeError, IndexError, ValueError):
            continue
        if acc_x > max_xy_accuracy or acc_y > max_xy_accuracy or acc_z > max_z_accuracy:
            camera.enabled = False
            disabled += 1
            print(f"  Disabled camera {camera.label}: "
                  f"GPS accuracy XY=({acc_x:.1f},{acc_y:.1f})m Z={acc_z:.1f}m "
                  f"exceeds threshold XY={max_xy_accuracy}m Z={max_z_accuracy}m")

    if disabled > 0:
        print(f"  Disabled {disabled} camera(s) with poor GPS accuracy")
    else:
        print(f"  All cameras within GPS accuracy thresholds")
    return disabled


def resolve_report_project_name_fallback(report_project_name, export_path, photos_folder):
    candidates = [
        report_project_name,
        os.path.splitext(os.path.basename(export_path or ""))[0],
        os.path.basename(photos_folder or ""),
    ]

    for candidate in candidates:
        if candidate:
            candidate_text = str(candidate).strip()
            if candidate_text:
                return candidate_text

    return os.path.splitext(os.path.basename(export_path or ""))[0] or os.path.basename(photos_folder or "")


def release_metashape_handles_for_cleanup(chunk, doc):
    """释放 Metashape 项目引用，减少 Windows 下文件锁占用"""
    chunk = None
    doc = None

    if os.name == "nt":
        gc.collect()
        time.sleep(3.0)

    return chunk, doc


def configure_metashape_language(language=DEFAULT_METASHAPE_LANGUAGE):
    if not language:
        print("Metashape语言: 保留当前设置")
        return True

    try:
        settings = Metashape.app.settings
        current_language = getattr(settings, "language", "")

        if current_language == language:
            print(f"Metashape语言: {language}")
            return True

        settings.language = language
        settings.save()
        print(f"Metashape语言已设置: {language}")
        return True
    except Exception as e:
        print(f"Metashape语言设置失败，继续执行当前流程: {e}")
        return False


def pipeline_noninteract(
    photos_folder=None,
    export_path=None,
    report_project_name=None,
    metashape_language=DEFAULT_METASHAPE_LANGUAGE,
    skip_calibrate_reflectance=False,
    skip_normalize_reflectance=False,
    reflectance_normalization_divisor=None,
    ms_band_indices=None,
):
    """
    多光谱数据非交互式完整流程自动化

    本服务仅处理多光谱数据。导出时会自动去除可见光RGB波段和Alpha通道，
    仅保留多光谱波段（默认 Band 1-4: Green, Red, RedEdge, NIR）。

    Args:
        photos_folder: 多光谱照片文件夹路径
        export_path: TIFF导出路径
        report_project_name: 报告中的项目名称（可选）
        metashape_language: Metashape 界面/报告语言
        skip_calibrate_reflectance: 是否跳过反射率校准
        skip_normalize_reflectance: 是否跳过反射率归一化
        reflectance_normalization_divisor: 反射率归一化除数（默认32768）
        ms_band_indices: 要保留的多光谱波段索引列表（1-based），
            Default [1, 2, 3, 4] corresponds to Green, Red, RedEdge, NIR

    Returns:
        bool: 是否成功
    """
    print("=" * 60)
    print("Metashape 多光谱数据非交互式完整流程自动化")
    print("=" * 60)
    configure_metashape_language(metashape_language)

    # 获取归一化除数
    if reflectance_normalization_divisor is None:
        config = Config.get_config()
        reflectance_normalization_divisor = getattr(config, 'reflectance_normalization_divisor', 32768)

    try:
        # ========== 参数验证 ==========
        if photos_folder is None:
            print("错误：必须指定多光谱照片文件夹路径")
            print("使用方法: python pipeline_noninteract.py <照片文件夹路径> --export-path <输出路径>")
            return False

        print(f"照片文件夹: {photos_folder}")

        if not os.path.exists(photos_folder):
            print(f"照片文件夹不存在: {photos_folder}")
            return False

        if export_path is None:
            print("错误：必须指定--export-path参数")
            return False

        # 处理导出路径
        if os.path.isdir(export_path) or export_path.endswith(os.sep):
            export_dir = export_path.rstrip(os.sep)
            export_path = os.path.join(export_dir, "multispectral_orthomosaic.tif")
        else:
            export_dir = os.path.dirname(export_path)

        # 确保导出目录存在
        if export_dir and not os.path.exists(export_dir):
            os.makedirs(export_dir, exist_ok=True)
            print(f"已创建导出目录: {export_dir}")

        project_base = export_dir
        print(f"项目文件和TIFF文件将保存到: {project_base}")
        print(f"最终TIFF文件: {export_path}")

        if not os.path.exists(project_base):
            os.makedirs(project_base, exist_ok=True)

        # ========== 初始化项目 ==========
        doc = Metashape.Document()
        chunk = doc.addChunk()
        chunk.label = "Multispectral Chunk"

        # ========== 1. 添加照片 ==========
        print(f"\n{'=' * 40}")
        print(f"[1/11] 导入多光谱照片...")
        print(f"{'=' * 40}")
        if not import_photos(chunk, photos_folder, include_rgb=False):
            print("多光谱照片导入失败")
            return False

        # 检查照片组完整性
        print("提示: 请确保已剔除起飞前、降落后、模糊、曝光异常、地物无效或缺失波段的照片")

        # ========== 2. 保存工程 ==========
        print(f"\n{'=' * 40}")
        print(f"[2/11] 保存工程文件...")
        print(f"{'=' * 40}")
        project_path = os.path.join(project_base, "multispectral_project.psx")
        print(f"工程路径: {project_path}")

        # ========== 3. 反射率校准 ==========
        print(f"\n{'=' * 40}")
        print(f"[3/11] 使用光照传感器进行反射率校准...")
        print(f"{'=' * 40}")
        if skip_calibrate_reflectance:
            print("已跳过反射率校准步骤 (skip_calibrate_reflectance=True)")
        else:
            if not calibrate_reflectance(chunk, use_reflectance_panels=False, use_sun_sensor=True):
                print("警告: 反射率校准失败，继续后续处理（如果数据不含光照传感器信息，可忽略此警告）")

        # 校准完成

        # ========== 4. 照片匹配 ==========
        print(f"\n{'=' * 40}")
        print(f"[4/11] 多光谱照片匹配...")
        print(f"{'=' * 40}")
        # Use downscale=1 (high quality) for multispectral to ensure
        # sufficient tie points for cross-band alignment
        if not match_photos(chunk, downscale=1):
            print("多光谱照片匹配失败")
            return False

        # ========== 5. 相机对齐 ==========
        print(f"\n{'=' * 40}")
        print(f"[5/11] 多光谱相机对齐...")
        print(f"{'=' * 40}")
        if not align_cameras(chunk):
            print("多光谱相机对齐失败")
            return False

        # 检查未对齐照片
        aligned_count = sum(1 for c in chunk.cameras if c.transform)
        total_count = len(chunk.cameras)
        if aligned_count < total_count:
            print(f"警告: {total_count - aligned_count} 张照片未对齐，可考虑剔除后重新处理")

        # --- Gradual Selection: filter bad tie points before optimization ---
        print(f"\n--- 渐进筛选 (Gradual Selection): 过滤不可靠的连接点 ---")
        apply_gradual_selection(chunk,
            max_reprojection_error=0.5,
            reconstruction_uncertainty_pct=10,
            projection_accuracy_pct=10)

        # --- GPS accuracy check ---
        print(f"\n--- GPS精度检查 ---")
        filter_cameras_by_gps_accuracy(chunk, max_xy_accuracy=10.0, max_z_accuracy=20.0)

        # ========== 6. 相机优化 ==========
        print(f"\n{'=' * 40}")
        print(f"[6/11] 多光谱相机优化...")
        print(f"{'=' * 40}")
        if not optimize_cameras(chunk):
            print("多光谱相机优化失败")
            return False

        # --- Second gradual selection pass: clean up after optimization ---
        print(f"\n--- 优化后二次筛选 ---")
        try:
            f = Metashape.TiePoints.Filter()
            f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
            removed = f.removePoints(0.4)
            print(f"  Post-optimization Reprojection Error filter: removed {removed} points (threshold: > 0.40 px)")
        except Exception as e:
            print(f"  Post-optimization filter skipped: {e}")

        # --- Final optimization pass with cleaned tie points ---
        print(f"\n--- 最终优化 ---")
        if not optimize_cameras(chunk):
            print("警告: 最终优化失败，使用第一次优化结果")

        # ========== 7. 建立密集点云 ==========
        print(f"\n{'=' * 40}")
        print(f"[7/11] 建立密集点云 (深度图 + 点云)...")
        print(f"{'=' * 40}")

        # 7a. 生成深度图
        print("--- 7a. 生成深度图 ---")
        # Use downscale=2 (high quality) for better geometric accuracy in orthomosaic
        if not build_depth_maps(chunk, downscale=2):
            print("深度图生成失败")
            return False
        print("深度图生成完成")

        # 7b. 生成密集点云
        print("--- 7b. 生成密集点云 ---")
        if not build_dense_cloud(chunk, points_spacing=0.05, point_colors=True):
            print("密集点云生成失败")
            return False

        # 保存包含密集点云的项目（与可见光流程完全一致）
        doc.save(project_path)
        print(f"工程已保存: {project_path}")

        # 重新加载项目，确保数据完整性（与可见光流程一致）
        doc.open(project_path, read_only=False)
        print("已重新加载项目")

        # 遍历chunk找有效数据（与可见光流程一致）
        valid_chunk = None
        for i, c in enumerate(doc.chunks):
            print(f"  检查chunk[{i}]: {c.label}, cameras={len(c.cameras)}")
            if c.cameras and len(c.cameras) > 0:
                aligned = sum(1 for cam in c.cameras if cam.transform)
                print(f"    对齐相机: {aligned}")
                if c.point_cloud:
                    print(f"    点云: 存在")
                    try:
                        n = len(c.point_cloud.points)
                        print(f"    点数: {n:,}")
                    except Exception:
                        pass
                    valid_chunk = c
                    break
                else:
                    print(f"    点云: 不存在")

        if valid_chunk is None:
            print("未找到有效chunk，回退使用内存中chunk")
            valid_chunk = chunk  # 使用未重新打开的 chunk

        chunk = valid_chunk

        # 获取投影信息
        projection_info = get_chunk_cgcs2000_3deg_info(chunk)
        if projection_info is None:
            print("未能根据相机坐标自动选择CGCS2000 3度带投影，后续将保留Metashape默认坐标系")
        else:
            print(
                "目标输出坐标系: "
                f"CGCS2000 / 3-degree Gauss-Kruger CM {projection_info['central_meridian']}E "
                f"(EPSG:{projection_info['epsg']}, 中心经度: {projection_info['center_longitude']:.6f})"
            )

        # ========== 8. 建立DEM ==========
        print(f"\n{'=' * 40}")
        print(f"[8/11] 建立DEM...")
        print(f"{'=' * 40}")
        if not build_dem(chunk):
            print("DEM生成失败")
            return False

        # ========== 9. 建立正射影像 ==========
        print(f"\n{'=' * 40}")
        print(f"[9/11] 建立多光谱正射影像...")
        print(f"{'=' * 40}")
        if chunk.elevation:
            surface_data = Metashape.ElevationData
            print("使用DEM数据作为表面数据源")
        else:
            surface_data = Metashape.ModelData
            print("使用模型数据作为表面数据源")

        if not build_orthomosaic(chunk, surface_data=surface_data):
            print("多光谱正射影像生成失败")
            return False

        # 保存正射影像阶段工程
        doc.save(project_path)
        print(f"工程已保存: {project_path}")

        # ========== 10. 导出结果 ==========
        print(f"\n{'=' * 40}")
        print(f"[10/11] 导出多光谱正射影像...")
        print(f"{'=' * 40}")

        metashape_export_path = get_metashape_orthomosaic_path(export_path)

        # This service handles four multispectral reflectance bands: Band 1-4.
        if ms_band_indices is None:
            from aqmi_ms.utils.gdal import MULTISPECTRAL_BAND_INDICES
            ms_band_indices = MULTISPECTRAL_BAND_INDICES
        ms_band_count = len(ms_band_indices)

        raw_tmp_path = export_path + ".raw_tmp.tif"

        target_projection = None
        if projection_info:
            target_epsg = projection_info["epsg"]
            try:
                target_projection = Metashape.OrthoProjection()
                target_projection.crs = Metashape.CoordinateSystem(f"EPSG::{target_epsg}")
                print(f"Metashape direct target CRS export: EPSG:{target_epsg}")
            except Exception as e:
                print(f"Warning: failed to create Metashape target CRS EPSG:{target_epsg}: {e}")
                target_projection = None

        # Export directly to the target CRS when possible. If Metashape cannot perform
        # the datum transformation, export in its native CRS and reproject with GDAL.
        export_source_path = raw_tmp_path
        direct_export_in_target_crs = False
        export_ok = export_orthomosaic(
            chunk, export_source_path,
            projection=target_projection,
            write_alpha=False,
            raster_transform=Metashape.RasterTransformNone
        )
        if export_ok and target_projection is not None:
            direct_export_in_target_crs = True

        if not export_ok and target_projection is not None:
            print("Metashape target CRS export failed; retrying native CRS export for GDAL reprojection")
            if os.path.exists(raw_tmp_path):
                try:
                    os.remove(raw_tmp_path)
                except OSError:
                    pass
            export_source_path = metashape_export_path
            export_ok = export_orthomosaic(
                chunk, export_source_path,
                projection=None,
                write_alpha=False,
                raster_transform=Metashape.RasterTransformNone
            )

        if not export_ok:
            print("Multispectral orthomosaic export failed")
            return False
        print(f"Exported: {export_source_path}")

        # Keep the four multispectral reflectance bands (Band 1-4).
        print(f"\n--- Keeping four multispectral reflectance bands (Band 1-4) ---")
        ms_extracted_path = export_source_path + ".ms_only.tif"
        if extract_multispectral_bands(export_source_path, ms_extracted_path, bands=ms_band_indices):
            try:
                os.replace(ms_extracted_path, export_source_path)
                print(f"已替换为仅含多光谱波段的文件: {export_source_path}")
            except OSError as e:
                print(f"替换文件失败: {e}，使用临时文件继续")
                export_source_path = ms_extracted_path
        else:
            print("警告: 多光谱波段提取失败，将继续使用原始导出（可能包含可见光波段）")

        # 10c. Coordinate handling
        if projection_info and direct_export_in_target_crs:
            print("\n--- Coordinate handling: already exported by Metashape in target CRS; skipping GDAL warp ---")
        elif projection_info:
            print("\n--- Coordinate handling: fallback GDAL warp ---")
            target_epsg = projection_info["epsg"]
            try:
                native_result = reproject_orthomosaic_with_gdal(
                    export_source_path,
                    raw_tmp_path,
                    target_epsg,
                    source_epsg=4326,
                )
                action = native_result.get("action")
                if action == "copied":
                    print(f"Source and target CRS matched; reused raster: EPSG:{target_epsg}")
                print(f"Coordinate conversion completed: {raw_tmp_path}")
            except Exception as e:
                print(f"Coordinate conversion failed: {e}")
                return False
        else:
            print("\n--- Coordinate handling: no target CRS detected; keeping Metashape export georeference ---")

        # 10d. 归一化反射率 → 最终输出文件
        print(f"\n--- 归一化反射率 (DN值 → 0-1反射率) ---")
        if skip_normalize_reflectance:
            # 跳过归一化：中间文件即为最终输出
            print("已跳过归一化反射率步骤 (skip_normalize_reflectance=True)")
            try:
                os.replace(raw_tmp_path, export_path)
                print(f"最终输出 (原始DN值): {export_path}")
            except OSError:
                import shutil
                shutil.copy2(raw_tmp_path, export_path)
                print(f"最终输出 (原始DN值): {export_path}")
        else:
            if normalize_reflectance_with_gdal(
                raw_tmp_path, export_path,
                divisor=reflectance_normalization_divisor
            ):
                print(f"反射率影像输出: {export_path}")
            else:
                print("警告: 归一化反射率失败，保留原始DN值作为输出")
                try:
                    os.replace(raw_tmp_path, export_path)
                except OSError:
                    import shutil
                    shutil.copy2(raw_tmp_path, export_path)

        # 10e. 清理中间临时文件
        cleanup_tmp_paths = [
            raw_tmp_path,
            metashape_export_path,
            export_source_path,
            raw_tmp_path + ".ms_only.tif",
            metashape_export_path + ".ms_only.tif",
            export_source_path + ".ms_only.tif",
            os.path.splitext(raw_tmp_path)[0] + ".jpeg",
            os.path.splitext(metashape_export_path)[0] + ".jpeg",
        ]
        seen_tmp_paths = set()
        for tmp in cleanup_tmp_paths:
            if not tmp:
                continue
            tmp_key = os.path.abspath(tmp)
            if tmp_key in seen_tmp_paths or tmp_key == os.path.abspath(export_path):
                continue
            seen_tmp_paths.add(tmp_key)
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        # ========== 生成处理报告（可选） ==========
        print(f"\n生成处理报告...")
        try:
            from export_english_report import export_english_report

            project_name = resolve_report_project_name_fallback(
                report_project_name,
                export_path,
                photos_folder,
            )

            report_filename = "processing_report_multispectral.pdf"
            report_path = os.path.join(project_base, report_filename)

            success = export_english_report(chunk, report_path, {
                "title": f"{project_name} - 多光谱处理报告",
                "description": f"{project_name}的多光谱数据处理报告",
                "location": "项目区域",
                "operator": "项目团队",
                "project_name": project_name
            })

            if success:
                print(f"✓ 处理报告生成成功: {report_filename}")
                if os.path.exists(report_path):
                    file_size = os.path.getsize(report_path) / 1024
                    print(f"  文件大小: {file_size:.1f} KB")
            else:
                print("  报告生成失败")
                report_path = None

        except Exception as e:
            print(f"  报告生成出错: {e}")
            import traceback
            traceback.print_exc()
            report_path = None

        # ========== 释放资源 & 清理 ==========
        chunk, doc = release_metashape_handles_for_cleanup(chunk, doc)

        print(f"\n清理中间项目文件...")
        cleanup_targets = [
            os.path.basename(project_path),
            os.path.basename(project_path).replace('.psx', '.files'),
            os.path.basename(metashape_export_path),
        ]

        for name in cleanup_targets:
            target_path = os.path.join(project_base, name)
            existed = os.path.exists(target_path)
            try:
                safe_remove_path(target_path)
                if existed and not os.path.exists(target_path):
                    print(f"已删除: {name}")
            except Exception as e:
                print(f"删除失败: {name}, 错误: {e}")

        # ========== 完成 ==========
        print(f"\n" + "=" * 60)
        print("多光谱数据处理流程完成！")
        print(f"多光谱反射率影像 ({ms_band_count}波段, Float32 0-1): {export_path}")
        if 'report_path' in locals() and report_path and os.path.exists(report_path):
            print(f"处理报告: {os.path.basename(report_path)}")
        print("=" * 60)

        return True

    except Exception as e:
        print(f"流程执行失败: {str(e)}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Metashape 多光谱数据非交互式完整流程自动化")
    parser.add_argument("photos_folder", help="多光谱照片文件夹路径（必需参数）")
    parser.add_argument("--export-path", required=True, help="TIFF导出路径（必需参数，可以是文件夹或.tif文件）")
    parser.add_argument("--report-project-name", help="处理报告中的项目名称（可选）")
    parser.add_argument(
        "--metashape-language",
        default=DEFAULT_METASHAPE_LANGUAGE,
        help="Metashape界面/报告语言，默认 zh_CN（简体中文）",
    )
    parser.add_argument(
        "--skip-calibrate-reflectance",
        action="store_true",
        help="跳过反射率校准步骤（适用于无光照传感器的数据）",
    )
    parser.add_argument(
        "--skip-normalize-reflectance",
        action="store_true",
        help="跳过反射率归一化步骤（保留原始DN值）",
    )
    parser.add_argument(
        "--reflectance-divisor",
        type=int,
        default=32768,
        help="反射率归一化除数，默认32768",
    )
    parser.add_argument(
        "--ms-bands",
        type=str,
        default="1,2,3,4",
        help="要保留的多光谱波段索引（1-based），逗号分隔，默认 1,2,3,4 "
             "(Band 1: Green, Band 2: Red, Band 3: RedEdge, Band 4: NIR)",
    )

    args = parser.parse_args()

    # 解析多光谱波段索引
    ms_band_indices = None
    if args.ms_bands:
        try:
            ms_band_indices = [int(b.strip()) for b in args.ms_bands.split(",") if b.strip()]
        except ValueError:
            print(f"警告: 无效的 --ms-bands 参数: {args.ms_bands}，使用默认值 [1,2,3,4]")
            ms_band_indices = None

    success = pipeline_noninteract(
        args.photos_folder,
        args.export_path,
        report_project_name=args.report_project_name,
        metashape_language=args.metashape_language,
        skip_calibrate_reflectance=args.skip_calibrate_reflectance,
        skip_normalize_reflectance=args.skip_normalize_reflectance,
        reflectance_normalization_divisor=args.reflectance_divisor,
        ms_band_indices=ms_band_indices,
    )

    if success:
        print("\n多光谱非交互式完整流程自动化成功!")
        sys.exit(0)
    else:
        print("\n多光谱非交互式完整流程自动化失败!")
        sys.exit(1)
