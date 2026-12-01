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
                     → 同步输出 NDVI 指数影像 (*_ndvi.tif)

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
from aqmi_ms.utils.timing import StageTimer, format_duration as _format_duration
from aqmi_ms.config import Config

DEFAULT_METASHAPE_LANGUAGE = "zh_CN"

# 导入所有多光谱处理模块
from Metashape_Workflow.import_photos import import_photos, apply_camera_accuracy
from Metashape_Workflow.calibrate_reflectance import calibrate_reflectance
from Metashape_Workflow.match_photos import match_photos
from Metashape_Workflow.align_cameras import align_cameras
from Metashape_Workflow.optimize_cameras import optimize_cameras
from Metashape_Workflow.build_depth_maps import build_depth_maps
from Metashape_Workflow.build_dense_cloud import build_dense_cloud
from Metashape_Workflow.build_dem import build_dem
from Metashape_Workflow.build_orthomosaic import build_orthomosaic
from Metashape_Workflow.export_orthomosaic import export_orthomosaic, resolve_export_projection
from Metashape_Workflow.normalize_reflectance import (
    normalize_reflectance_with_gdal,
    extract_multispectral_bands,
    export_ndvi_with_gdal,
    trim_border_allband_nodata,
)


def _valid_tie_count(chunk):
    """有效连接点数 (removePoints 只标记无效, len(points) 含无效点不会变小)."""
    return sum(1 for p in chunk.tie_points.points if p.valid)


def _remove_worst_points(chunk, criterion, worst_pct):
    """按准则把最差 worst_pct% 的有效连接点标记为无效, 返回 (删除数, 阈值).

    Metashape 2.x 的 ``removePoints(threshold)`` 删除准则值 > threshold 的点,
    但只做"标记无效"——``len(points)`` 不变、不返回数量; 阈值从
    ``filter.values`` (仅含有效点)的分位求出, 删除数用有效点数差值计算。
    """
    f = Metashape.TiePoints.Filter()
    f.init(chunk, criterion)
    values = sorted(f.values)
    if len(values) < 2:
        return 0, None

    count_to_remove = int(round(len(values) * worst_pct / 100.0))
    count_to_remove = min(max(count_to_remove, 1), len(values) - 1)
    threshold = values[len(values) - count_to_remove]

    valid_before = _valid_tie_count(chunk)
    f.removePoints(threshold)
    removed = valid_before - _valid_tie_count(chunk)
    return removed, threshold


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

    points_before = _valid_tie_count(chunk)

    try:
        removed, threshold = _remove_worst_points(
            chunk, Metashape.TiePoints.Filter.ReconstructionUncertainty,
            worst_pct=reconstruction_uncertainty_pct)
        print(f"  Reconstruction Uncertainty: removed {removed} points "
              f"(worst {reconstruction_uncertainty_pct}%, cutoff {threshold:.4g})")
    except Exception as e:
        print(f"  Reconstruction Uncertainty filter skipped: {e}")

    try:
        removed, threshold = _remove_worst_points(
            chunk, Metashape.TiePoints.Filter.ProjectionAccuracy,
            worst_pct=projection_accuracy_pct)
        print(f"  Projection Accuracy: removed {removed} points "
              f"(worst {projection_accuracy_pct}%, cutoff {threshold:.4g})")
    except Exception as e:
        print(f"  Projection Accuracy filter skipped: {e}")

    try:
        before = _valid_tie_count(chunk)
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
        f.removePoints(max_reprojection_error)
        removed = before - _valid_tie_count(chunk)
        print(f"  Reprojection Error: removed {removed} points "
              f"(threshold: > {max_reprojection_error:.2f} px)")
    except Exception as e:
        print(f"  Reprojection Error filter skipped: {e}")

    points_after = _valid_tie_count(chunk)
    if points_before > 0:
        retention = 100.0 * points_after / points_before
        print(f"  有效连接点: {points_before:,} → {points_after:,} "
              f"({retention:.1f}% retained)")


def filter_cameras_by_gps_accuracy(chunk, max_xy_accuracy=10.0, max_z_accuracy=20.0):
    """Disable cameras with poor GPS accuracy to prevent trajectory drift.

    Cameras with GPS accuracy worse than the thresholds are disabled
    (enabled=False, not removed). Metashape 对 enabled=False 的相机不再参与
    任何后续处理(匹配/优化/重建), 等效于从本 chunk 剔除但保留照片数据。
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


def save_project_rebind_chunk(doc, chunk, project_path):
    """保存工程并返回重新绑定的 chunk 引用.

    Metashape 的 doc.save() 落盘后会在内部重新加载文档（控制台可见
    SaveProject 后紧跟 LoadProject），此前持有的 chunk 引用从此指向
    孤立的内存副本：后续处理结果只存在于副本中，永远不会写入工程，
    再次 save 也因真文档无变更而变成 0 秒空保存。因此每次保存后必须
    重新从 doc 获取 chunk。
    """
    doc.save(project_path)
    for candidate in doc.chunks:
        if chunk.key and candidate.key == chunk.key:
            return candidate
    if len(doc.chunks) == 1:
        return doc.chunks[0]
    for candidate in doc.chunks:
        if candidate.label == chunk.label:
            return candidate
    raise RuntimeError(
        f"保存后无法重新定位 chunk (key={chunk.key}, label={chunk.label!r})")


def export_multispectral_outputs(chunk, export_path, timer, ms_band_indices=None,
                                 skip_normalize_reflectance=False,
                                 reflectance_normalization_divisor=32768,
                                 export_epsg=None):
    """阶段10: 导出正射 → 提取多光谱波段 → 归一化 → 边缘NoData裁剪 → NDVI → 清理.

    export_epsg: 导出重投影(--epsg); None=不重投影(工程坐标系 WGS84),
        'cgcs2000'=自动选 CGCS2000 三度带, 'wgs84'/'wgs1984'/'utm'=自动选
        WGS84 UTM 带, 数字=显式 EPSG; 'auto' 已移除(传值直接报错)。

    Returns:
        tuple[bool, str | None, int]: (导出是否成功, ndvi_path, ms_band_count)
    """
    print(f"\n{'=' * 40}")
    print(f"[10/11] 导出多光谱正射影像...")
    print(f"{'=' * 40}")
    timer.start("10. 导出/归一化/NDVI")

    # This service handles four multispectral reflectance bands: Band 1-4.
    if ms_band_indices is None:
        from aqmi_ms.utils.gdal import MULTISPECTRAL_BAND_INDICES
        ms_band_indices = MULTISPECTRAL_BAND_INDICES
    ms_band_count = len(ms_band_indices)

    # Export in native WGS84 CRS (same as original drone photos).
    # No CGCS2000 reprojection — output coordinates match the drone's native system.
    export_source_path = export_path + ".raw_tmp.tif"

    # 导出投影: 缺省保持工程坐标系(与原始无人机 WGS84 一致, 历史行为);
    # --epsg 时由 Metashape 在导出时重投影(后续波段提取/归一化/NDVI 均为
    # 波段内运算, 不受坐标系影响, 成品随之变为目标坐标系)
    export_projection = resolve_export_projection(chunk, export_epsg)
    if export_projection is None:
        print("导出坐标: WGS84 (与原始无人机保持一致)")
    else:
        print(f"导出坐标: 重投影至指定坐标系(--epsg={export_epsg})")
    export_ok = export_orthomosaic(
        chunk, export_source_path,
        projection=export_projection,
        write_alpha=False,
        raster_transform=Metashape.RasterTransformNone
    )

    if not export_ok:
        print("Multispectral orthomosaic export failed")
        return False, None, ms_band_count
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

    # Coordinate handling: keep WGS84 (native drone CRS), no reprojection.

    # 10d. 归一化反射率 → 最终输出文件
    print(f"\n--- 归一化反射率 (DN值 → 0-1反射率) ---")
    if skip_normalize_reflectance:
        # 跳过归一化：中间文件即为最终输出
        print("已跳过归一化反射率步骤 (skip_normalize_reflectance=True)")
        try:
            os.replace(export_source_path, export_path)
            print(f"最终输出 (原始DN值): {export_path}")
        except OSError:
            import shutil
            shutil.copy2(export_source_path, export_path)
            print(f"最终输出 (原始DN值): {export_path}")
    else:
        if normalize_reflectance_with_gdal(
            export_source_path, export_path,
            divisor=reflectance_normalization_divisor
        ):
            print(f"反射率影像输出: {export_path}")
        else:
            print("警告: 归一化反射率失败，保留原始DN值作为输出")
            try:
                os.replace(export_source_path, export_path)
            except OSError:
                import shutil
                shutil.copy2(export_source_path, export_path)

    # 10e. Trim outer margins where ALL bands are NoData (keep interior holes)
    print(f"\n--- 裁剪四周全波段 NoData ---")
    if os.path.exists(export_path):
        if not trim_border_allband_nodata(export_path):
            print("警告: 边缘全波段NoData裁剪失败，继续使用未裁剪正射成果")
    else:
        print(f"警告: 多光谱输出不存在，跳过边缘裁剪: {export_path}")

    # 10f. NDVI index beside the multispectral reflectance product
    print(f"\n--- 计算 NDVI 指数影像 ---")
    ndvi_path = None
    if os.path.exists(export_path):
        ndvi_path = export_ndvi_with_gdal(export_path)
        if not ndvi_path:
            print("警告: NDVI 计算失败，继续保留多光谱正射成果")
    else:
        print(f"警告: 多光谱输出不存在，跳过 NDVI: {export_path}")

    # 10g. 清理中间临时文件
    cleanup_tmp_paths = [
        export_source_path,
        export_source_path + ".ms_only.tif",
    ]
    seen_tmp_paths = set()
    for tmp in cleanup_tmp_paths:
        if not tmp:
            continue
        tmp_key = os.path.abspath(tmp)
        if tmp_key == os.path.abspath(export_path):
            continue
        seen_tmp_paths.add(tmp_key)
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass

    return True, ndvi_path, ms_band_count


def generate_multispectral_report(chunk, project_base, export_path, photos_folder,
                                  report_project_name, timer):
    """阶段11: 生成处理报告（失败仅告警，不中断流程）.

    Returns:
        str | None: 报告路径
    """
    print(f"\n生成处理报告...")
    timer.start("11. 处理报告")
    report_path = None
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
            # 封面图按反射率原始量程渲染会发暗, 用 ms.tif 重合成明亮预览替换
            if os.path.isfile(export_path):
                try:
                    from aqmi_ms.utils.report_cover import brighten_report_cover_via_venv
                    brighten_report_cover_via_venv(report_path, export_path)
                except Exception as e:
                    print(f"  警告: 报告封面预览增亮失败(不影响报告本身): {e}")
        else:
            print("  报告生成失败")
            report_path = None

    except Exception as e:
        print(f"  报告生成出错: {e}")
        import traceback
        traceback.print_exc()
        report_path = None

    return report_path


def _detect_completed_stages(chunk):
    """检测工程中已完成的处理阶段，供断点恢复逐级跳过."""

    def _has_tie_points(target):
        tie_points = getattr(target, "tie_points", None)
        try:
            return tie_points is not None and len(tie_points.points) > 0
        except Exception:
            return False

    # 注意: 大点云 len(points) 可能触发惰性加载失败，用对象存在性判断
    return {
        "photos": bool(chunk.cameras) and len(chunk.cameras) > 0,
        "tie_points": _has_tie_points(chunk),
        "aligned": any(camera.transform for camera in chunk.cameras),
        "depth_maps": bool(getattr(chunk, "depth_maps", None)),
        "point_cloud": bool(getattr(chunk, "point_cloud", None)),
        "dem": bool(getattr(chunk, "elevation", None)),
        "ortho": bool(getattr(chunk, "orthomosaic", None)),
    }


def _format_size(path):
    size = os.path.getsize(path)
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f} MB"
    return f"{size / 1024:.0f} KB"


def _print_run_summary(chunk, products=(), bands=None, extra=()):
    """统一成果摘要: 产物清单+大小、GSD、坐标系、波段、对齐率、连接点、重投影误差."""
    print("\n" + "=" * 60)
    print("成果清单")
    print("=" * 60)
    for path in products:
        if path and os.path.isfile(path):
            print(f"  产物: {path} ({_format_size(path)})")
    try:
        gsd = getattr(chunk.orthomosaic, "resolution", None) if chunk.orthomosaic else None
        if gsd:
            print(f"  GSD: {float(gsd):.4f} m/pix")
    except Exception:
        pass
    try:
        if chunk.crs:
            print(f"  坐标系: {chunk.crs.name}")
    except Exception:
        pass
    if bands:
        print(f"  波段: {bands}")
    try:
        total = len(chunk.cameras)
        if total:
            aligned = sum(1 for c in chunk.cameras if c.transform)
            print(f"  相机对齐: {aligned}/{total} ({100.0 * aligned / total:.1f}%)")
    except Exception:
        pass
    try:
        if chunk.tie_points is not None and chunk.tie_points.points is not None:
            print(f"  连接点: {_valid_tie_count(chunk):,} (有效)")
    except Exception:
        pass
    try:
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
        values = list(f.values)
        if values:
            print(f"  重投影误差: 平均 {sum(values) / len(values):.3f} px, "
                  f"最大 {max(values):.3f} px")
    except Exception:
        pass
    for line in extra:
        if line:
            print(f"  {line}")
    print("=" * 60)


def pipeline_noninteract(
    photos_folder=None,
    export_path=None,
    report_project_name=None,
    metashape_language=DEFAULT_METASHAPE_LANGUAGE,
    skip_calibrate_reflectance=False,
    skip_normalize_reflectance=False,
    reflectance_normalization_divisor=None,
    ms_band_indices=None,
    keep_project=False,
    match_downscale=None,
    depth_downscale=None,
    workitem_size_cameras=None,
    refine_seamlines=None,
    export_epsg=None,
    resume_project=None,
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
        match_downscale: 照片匹配分辨率档位; 缺省 1(High)
        depth_downscale: 深度图分辨率档位; 缺省 2(High)
        workitem_size_cameras: 匹配/深度图单任务相机数上限 (Metashape 2.1+);
            None 表示使用 Metashape 默认
        refine_seamlines: 是否优化拼接线; None/False 关闭(默认)。
            多光谱 multiplane 相机组开启会得到空接缝线拓扑, 直接报
            "Empty orthomosaic"(2026-10-27 实测), 仅在确认版本支持时显式传 True
        resume_project: 已保存的 .psx 工程路径; 提供时进入断点恢复模式，
            自动检测已完成阶段（照片/匹配/对齐/深度图/点云/DEM/正射/成品）
            并逐级跳过，从第一个未完成阶段继续
        export_epsg: 导出重投影; None=不重投影(工程坐标系 WGS84),
            'cgcs2000'=自动选 CGCS2000 三度带, 'wgs84'/'wgs1984'/'utm'=自动选
            WGS84 UTM 带, 数字=显式 EPSG; 'auto' 已移除(传值直接报错)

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

    # ========== 参数设置总览 ==========
    print(f"\n{'─' * 50}")
    print("【参数设置总览 — 与 Metashape GUI/API 默认对比】")
    print(f"{'─' * 50}")
    print("  说明: 下列为管线实际使用值; 「不一致」表示相对 Metashape 默认有改动")
    print("  各阶段开始时会再打印完整参数表 (当前值 | 默认 | 一致/不一致)")
    print()
    print("  [导入] MultiplaneLayout + DJI四波段分组 | load_xmp_accuracy=True  ← 不一致")
    print("  [反射率校准] panels=False, sun_sensor=True  ← 与API默认相反")
    print("  [匹配] downscale=1(High); keypoint=40000; tiepoint=4000; mask=无")
    print("         guided_matching=关; filter_stationary_points=关  ← 对齐GUI默认")
    print("  [对齐] min_image=3; adaptive_fitting=关; reset_alignment=开  ← 对齐GUI默认")
    print("  [渐进筛选] RU=10%, PA=10%, RE=0.5px  ← GUI无固定默认(手动工具), 管线自定义")
    print("  [GPS过滤] XY≤10m, Z≤20m  ← 管线自定义(GUI无对应步骤)")
    print("  [优化] f/cx/cy/k1-k3/p1/p2 开; b1/b2/k4 关; 自适应/协方差/附加校正关  ← 对齐GUI默认")
    print("  [深度图] downscale=2(High); 默认Medium=4  ← 不一致; filter_mode=Mild(API默认; GUI默认Aggressive)")
    print("  [密集点云] points_spacing=0.1m  ← 对齐GUI/API默认")
    print("  [DEM] interpolation=Extrapolated; 默认Enabled  ← 不一致")
    print("  [正射] surface=ElevationData(有DEM); refine_seamlines=默认关(multiplane 开启致 Empty orthomosaic)")
    print(f"  [导出/后处理] 波段={ms_band_indices if ms_band_indices else '[1,2,3,4]'}; "
          f"归一化={'跳过' if skip_normalize_reflectance else f'DN/{reflectance_normalization_divisor}'}")
    print(f"{'─' * 50}")

    timer = StageTimer("多光谱数据处理")
    ndvi_path = None
    ms_band_count = 0
    report_path = None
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

        # Metashape 2.x 无内部日志开关(Settings.verbose 已移除),
        # 刷屏行由启动器读取线程过滤 (aqmi/utils/metashape_output.py)

        # ========== 0. 初始化 / 断点恢复 ==========
        if resume_project:
            print(f"\n{'=' * 40}")
            print("[0/11] 断点恢复: 打开已有工程")
            print(f"{'=' * 40}")
            timer.start("0. 断点恢复")
            if not os.path.exists(resume_project):
                print(f"错误: 恢复工程不存在: {resume_project}")
                return False
            project_base = os.path.dirname(os.path.abspath(resume_project))
            project_path = resume_project
            doc = Metashape.Document()
            doc.open(resume_project, read_only=False)
            chunk = None
            for c in doc.chunks:
                if c.cameras and len(c.cameras) > 0:
                    chunk = c
                    break
            if chunk is None:
                print(f"错误: 工程中没有包含照片的 chunk: {resume_project}")
                return False
            print(f"已恢复工程: {resume_project}")
            print(f"chunk: {chunk.label!r}, 照片: {len(chunk.cameras)}")
        else:
            timer.start("0. 工程初始化")
            doc = Metashape.Document()
            chunk = doc.addChunk()
            chunk.label = "Multispectral Chunk"
        already = _detect_completed_stages(chunk)
        if resume_project:
            print("断点检测: " + ", ".join(
                f"{key}={'✓' if value else '✗'}" for key, value in already.items()))

        # ========== 1. 添加照片 ==========
        timer.start("1. 导入多光谱照片")
        if already["photos"]:
            print("[1/11] 工程已含照片，跳过导入")
            timer.end()
        else:
            print(f"\n{'=' * 40}")
            print(f"[1/11] 导入多光谱照片...")
            print(f"{'=' * 40}")
            if not import_photos(chunk, photos_folder):
                print("ERROR: 多光谱照片导入失败")
                return False

        # 检查照片组完整性
        print("提示: 请确保已剔除起飞前、降落后、模糊、曝光异常、地物无效或缺失波段的照片")

        # 分辨率档位: 全部显式指定，缺省为原生/High (无自动降档)
        frame_count = 0
        for camera in chunk.cameras:
            frames = getattr(camera, "frames", None)
            frame_count += len(frames) if frames else 1
        if match_downscale is None:
            match_downscale = 1
        if depth_downscale is None:
            depth_downscale = 2
        if refine_seamlines is None:
            # 多光谱(multiplane 相机组)开启接缝线优化会得到空拓扑 →
            # "Empty orthomosaic", 保持默认关闭
            refine_seamlines = False
        print(f"影像帧数(含波段): {frame_count}")
        print(f"匹配 downscale={match_downscale}; 深度图 downscale={depth_downscale}")
        print(f"接缝线优化={refine_seamlines}"
              f" (可用 --match-downscale/--depth-downscale 等覆盖)")

        if not resume_project:
            project_path = os.path.join(project_base, "multispectral_project.psx")
        print(f"工程路径: {project_path}")

        # ========== 3. 反射率校准 ==========
        timer.start("3. 反射率校准")
        if already["photos"] and already["tie_points"]:
            print("[3/11] 已有连接点（校准随上次流程已完成），跳过反射率校准")
            timer.end()
        elif skip_calibrate_reflectance:
            print("已跳过反射率校准步骤 (skip_calibrate_reflectance=True)")
            timer.end()
        else:
            print(f"\n{'=' * 40}")
            print(f"[3/11] 使用光照传感器进行反射率校准...")
            print(f"{'=' * 40}")
            if not calibrate_reflectance(chunk, use_reflectance_panels=False, use_sun_sensor=True):
                print("警告: 反射率校准失败，继续后续处理（如果数据不含光照传感器信息，可忽略此警告）")
        # 阶段落盘: 断点可从校准后恢复
        chunk = save_project_rebind_chunk(doc, chunk, project_path)

        # 校准完成

        # ========== 4. 照片匹配 ==========
        timer.start("4. 照片匹配")
        if already["tie_points"]:
            print("[4/11] 工程已含连接点，跳过照片匹配")
            timer.end()
        else:
            print(f"\n{'=' * 40}")
            print(f"[4/11] 多光谱照片匹配...")
            print(f"{'=' * 40}")
            # downscale 自动选择: 小数据集 1(High) 保证跨波段匹配特征量,
            # 大数据集 2 防止内存溢出
            if not match_photos(chunk, downscale=match_downscale,
                                workitem_size_cameras=workitem_size_cameras):
                print("ERROR: 多光谱照片匹配失败")
                return False
            # 阶段落盘: 断点可从匹配后恢复
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
            print(f"工程已保存: {project_path}")

        # ========== 5. 相机对齐 ==========
        timer.start("5. 相机对齐与筛选")
        run_optimize = not already["aligned"]
        if already["aligned"]:
            unaligned_labels = [c.label for c in chunk.cameras if not c.transform]
            if unaligned_labels:
                print(f"[5/11] 相机已对齐，跳过对齐与筛选（其中 {len(unaligned_labels)} 张照片未对齐）:")
                for label in unaligned_labels:
                    print(f"  未对齐: {label}")
            else:
                print("[5/11] 相机已对齐，跳过对齐与筛选")
            timer.end()
        else:
            print(f"\n{'=' * 40}")
            print(f"[5/11] 多光谱相机对齐...")
            print(f"{'=' * 40}")
            if not align_cameras(chunk):
                print("ERROR: 多光谱相机对齐失败")
                return False

            # 检查未对齐照片
            aligned_count = sum(1 for c in chunk.cameras if c.transform)
            total_count = len(chunk.cameras)
            if aligned_count < total_count:
                print(f"警告: {total_count - aligned_count} 张照片未对齐，可考虑剔除后重新处理")

            # 对齐完成后显式设置 GPS 精度，让 Bundle Adjustment 将已建立的良好几何
            # 整体对齐到 GPS，而非从零开始就被紧约束锁死（可避免单航线场景扭曲）。
            # 必须早于下方 filter_cameras_by_gps_accuracy 执行——该过滤读取 location_accuracy
            apply_camera_accuracy(chunk)

            # --- Gradual Selection: filter bad tie points before optimization ---
            from Metashape_Workflow.param_report import print_param_block

            print_param_block(
                "渐进筛选 Gradual Selection (vs Metashape默认)",
                [
                    ("ReconstructionUncertainty", "worst 10%", "无固定默认", "GUI手动工具无处理默认值; 管线自定义"),
                    ("ProjectionAccuracy", "worst 10%", "无固定默认", "管线自定义"),
                    ("ReprojectionError", ">0.5 px", "无固定默认", "管线自定义"),
                ],
            )
            apply_gradual_selection(chunk,
                max_reprojection_error=0.5,
                reconstruction_uncertainty_pct=10,
                projection_accuracy_pct=10)

            # --- GPS accuracy check ---
            print_param_block(
                "GPS精度检查 (vs Metashape默认)",
                [
                    ("max_xy_accuracy_m", 10.0, "无对应步骤", "管线自定义: 超限则禁用相机"),
                    ("max_z_accuracy_m", 20.0, "无对应步骤", "管线自定义"),
                ],
            )
            filter_cameras_by_gps_accuracy(chunk, max_xy_accuracy=10.0, max_z_accuracy=20.0)
            # 阶段落盘: 断点可从对齐后恢复
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
            print(f"工程已保存: {project_path}")

        # ========== 6. 相机优化 ==========
        timer.start("6. 相机优化")
        if not run_optimize:
            print("[6/11] 相机已对齐（优化随上次流程已完成），跳过相机优化")
            timer.end()
        else:
            print(f"\n{'=' * 40}")
            print(f"[6/11] 多光谱相机优化...")
            print(f"{'=' * 40}")

            # 关键：optimizeCameras 是局部优化，无法纠正 alignCameras 阶段漂出的大偏移
            # （如单航线 120m 架次 ~86m 东偏，见可见光管线同款修复）。先对整个重建做
            # 刚性对齐（平移+旋转+缩放）把重建拉回 GPS 参考坐标，再由 optimizeCameras
            # 做精细优化。
            try:
                chunk.updateTransform()
                print("已执行 chunk.updateTransform() 刚性对齐到 GPS 参考坐标")
            except Exception as e:
                print(f"chunk.updateTransform() 失败，继续优化: {e}")

            if not optimize_cameras(chunk):
                print("ERROR: 多光谱相机优化失败")
                return False

            # --- Second gradual selection pass: clean up after optimization ---
            print_param_block(
                "优化后二次筛选 (vs Metashape默认)",
                [
                    ("ReprojectionError", ">0.4 px", "无固定默认", "比初次0.5px更严; 管线自定义"),
                ],
            )
            try:
                before = _valid_tie_count(chunk)
                f = Metashape.TiePoints.Filter()
                f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
                f.removePoints(0.4)
                removed = before - _valid_tie_count(chunk)
                print(f"  Post-optimization Reprojection Error filter: removed {removed} points (threshold: > 0.40 px)")
            except Exception as e:
                print(f"  Post-optimization filter skipped: {e}")

            # --- Final optimization pass with cleaned tie points ---
            print(f"\n--- 最终优化 ---")
            if not optimize_cameras(chunk):
                print("警告: 最终优化失败，使用第一次优化结果")
            # 阶段落盘: 断点可从优化后恢复
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
            print(f"工程已保存: {project_path}")

        # ========== 7. 建立密集点云 ==========
        print(f"\n{'=' * 40}")
        print(f"[7/11] 建立密集点云 (深度图 + 点云)...")
        print(f"{'=' * 40}")
        timer.start("7. 密集点云")

        did_dense_work = False

        # 7a. 生成深度图
        if already["depth_maps"]:
            print("--- 7a. 工程已含深度图，跳过 ---")
        else:
            print("--- 7a. 生成深度图 ---")
            # downscale 自动选择: 小数据集 2(High) 提高几何精度,
            # 大数据集 4(Medium) 防止内存溢出
            if not build_depth_maps(chunk, downscale=depth_downscale,
                                    workitem_size_cameras=workitem_size_cameras):
                print("ERROR: 深度图生成失败")
                return False
            print("深度图生成完成")
            did_dense_work = True

        # 7b. 生成密集点云
        if already["point_cloud"]:
            print("--- 7b. 工程已含密集点云，跳过 ---")
        else:
            print("--- 7b. 生成密集点云 ---")
            if not build_dense_cloud(chunk, points_spacing=0.1, point_colors=True):
                print("ERROR: 密集点云生成失败")
                return False
            did_dense_work = True

        if did_dense_work:
            # 保存包含密集点云的项目（与可见光流程完全一致）
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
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
                        n = getattr(c.point_cloud, "point_count", 0)
                        if n:
                            print(f"    点数: {n:,}")
                        valid_chunk = c
                        break
                    else:
                        print(f"    点云: 不存在")

            if valid_chunk is None:
                print("未找到有效chunk，回退使用内存中chunk")
                valid_chunk = chunk  # 使用未重新打开的 chunk

            chunk = valid_chunk
        else:
            print("[7/11] 深度图与密集点云均已存在，跳过重建")

        print("坐标系统: WGS84 (与原始无人机GPS一致，全程不转换)")

        # ========== 8. 建立DEM ==========
        print(f"\n{'=' * 40}")
        print(f"[8/11] 建立DEM...")
        print(f"{'=' * 40}")
        timer.start("8. 建立DEM")
        if already["dem"]:
            print("工程已含DEM，跳过")
            timer.end()
        else:
            if not build_dem(chunk):
                print("ERROR: DEM生成失败")
                return False
            # 阶段落盘: 断点可从DEM后恢复
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
            print(f"工程已保存: {project_path}")

        # ========== 9. 建立正射影像 ==========
        print(f"\n{'=' * 40}")
        print(f"[9/11] 建立多光谱正射影像...")
        print(f"{'=' * 40}")
        timer.start("9. 建立正射影像")
        if already["ortho"]:
            print("工程已含正射影像，跳过重建")
            timer.end()
        else:
            if chunk.elevation:
                surface_data = Metashape.ElevationData
                print("使用DEM数据作为表面数据源")
            else:
                surface_data = Metashape.ModelData
                print("使用模型数据作为表面数据源")

            if not build_orthomosaic(chunk, surface_data=surface_data,
                                     refine_seamlines=refine_seamlines):
                print("ERROR: 多光谱正射影像生成失败")
                return False

            # 保存正射影像阶段工程
            chunk = save_project_rebind_chunk(doc, chunk, project_path)
            print(f"工程已保存: {project_path}")

        # ========== 10. 导出结果 ==========
        from aqmi_ms.utils.gdal import default_ndvi_output_path

        expected_ndvi_path = default_ndvi_output_path(export_path)
        if os.path.isfile(export_path) and os.path.isfile(expected_ndvi_path):
            print(f"[10/11] 成品与NDVI已存在，跳过导出: {export_path}")
            print("（如需强制重新导出，请先删除成品文件）")
            timer.start("10. 导出/归一化/NDVI")
            timer.end()
            ndvi_path = expected_ndvi_path
            ms_band_count = len(ms_band_indices) if ms_band_indices else 4
        else:
            export_ok, ndvi_path, ms_band_count = export_multispectral_outputs(
                chunk, export_path, timer,
                ms_band_indices=ms_band_indices,
                skip_normalize_reflectance=skip_normalize_reflectance,
                reflectance_normalization_divisor=reflectance_normalization_divisor,
                export_epsg=export_epsg,
            )
            if not export_ok:
                return False

        # ========== 生成处理报告（可选） ==========
        report_path = generate_multispectral_report(
            chunk, project_base, export_path, photos_folder,
            report_project_name, timer)

        # ========== 释放资源 & 清理 ==========
        # (计时标签不带编号: 阶段编号在 0-11 之外还有互斥的双 0 与缺 2, 编号无一致序列)
        timer.start("资源清理")
        chunk, doc = release_metashape_handles_for_cleanup(chunk, doc)

        if keep_project:
            print(f"\n保留工程文件 (--keep-project): {project_path}")
        else:
            print(f"\n清理中间项目文件...")
            cleanup_targets = [
                os.path.basename(project_path),
                os.path.basename(project_path).replace('.psx', '.files'),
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
        timer.end()
        print(f"\n" + "=" * 60)
        print("多光谱数据处理流程完成！")
        print("=" * 60)
        _print_run_summary(
            chunk,
            products=[export_path, ndvi_path, report_path],
            bands=f"{ms_band_count} (Green/Red/RedEdge/NIR, Float32 反射率0-1)",
        )

        return True

    except Exception as e:
        print(f"ERROR: 流程执行失败: {str(e)}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        timer.summary()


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
    parser.add_argument(
        "--epsg",
        default=None,
        help="导出重投影: 数字如 4546 显式指定 EPSG; cgcs2000=自动选CGCS2000三度带; wgs84/utm=自动选WGS84 UTM带; 缺省不重投影(工程坐标系 WGS84)",
    )
    parser.add_argument(
        "--keep-project",
        action="store_true",
        help="保留 Metashape 工程文件 (.psx)，用于后续 Smart ROI 裁切等后处理",
    )
    parser.add_argument(
        "--resume-project",
        default=None,
        help="断点恢复: 已保存的 .psx 工程路径; 自动检测已完成阶段并逐级跳过",
    )
    parser.add_argument(
        "--match-downscale",
        type=int,
        default=None,
        help="照片匹配分辨率档位; 缺省1(GUI默认High)",
    )
    parser.add_argument(
        "--depth-downscale",
        type=int,
        default=None,
        help="深度图分辨率档位; 缺省2(High)",
    )
    parser.add_argument(
        "--workitem-size-cameras",
        type=int,
        default=None,
        help="匹配/深度图单任务相机数上限(Metashape 2.1+), 降低可省内存",
    )
    parser.add_argument(
        "--refine-seamlines",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="拼接线优化(多光谱默认关闭: multiplane 开启实测报 Empty orthomosaic); "
             "显式 --refine-seamlines 可强制开启",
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
        keep_project=args.keep_project,
        resume_project=args.resume_project,
        match_downscale=args.match_downscale,
        depth_downscale=args.depth_downscale,
        workitem_size_cameras=args.workitem_size_cameras,
        refine_seamlines=args.refine_seamlines,
        export_epsg=args.epsg,
    )

    if success:
        print("\n多光谱非交互式完整流程自动化成功!")
        sys.exit(0)
    else:
        print("\nERROR: 多光谱非交互式完整流程自动化失败!")
        sys.exit(1)
