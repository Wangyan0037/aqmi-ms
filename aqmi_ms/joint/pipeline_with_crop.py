#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pipeline + Smart Crop combined runner.

Runs the full multispectral processing pipeline, then immediately
applies smart crop to the output -- all in a single Metashape session.

Usage::

    metashape.exe -r pipeline_with_crop.py <photos_folder> --export-path <tif>
        --crop-extra-top-px 600 --crop-extra-bottom-px -100 ...

Pipeline params are passed through to ``pipeline_noninteract``;
crop params are forwarded to ``run_smart_crop`` (prefix: ``--crop-*``,
``--confidence-threshold`` / ``--min-coverage-*``).
"""

import argparse
import os
import sys
import time

# --- project root on sys.path -------------------------------------------------
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from aqmi_ms.joint.pipeline_noninteract import (
    pipeline_noninteract,
    DEFAULT_METASHAPE_LANGUAGE,
    StageTimer,
    _format_duration,
)
from aqmi_ms.joint.run_smart_crop import run_smart_crop


def _finalize_ms_pyramids(ms_tiff, cropped_tiff, build_pyramids):
    """为多光谱产物构建外置金字塔(.ovr)，供 ArcMap 秒开查看."""
    if not build_pyramids:
        return
    try:
        # build_raster_pyramids 依赖 numpy, Metashape 内嵌 Python 没有,
        # 必须通过 venv 子进程执行 (与 NDVI/边缘裁剪同一机制)
        from aqmi_ms.utils.gdal import (
            build_raster_pyramids_via_venv,
            default_ndvi_output_path,
        )

        for path in (ms_tiff, cropped_tiff, default_ndvi_output_path(ms_tiff)):
            if path and os.path.isfile(path):
                build_raster_pyramids_via_venv(path)
    except Exception as e:
        print(f"警告: 多光谱金字塔构建失败: {e}")


def _recompute_ndvi_follow_crop(export_abs, crop_output):
    """按裁剪范围重算 NDVI, 覆盖 ms_ndvi.tif(失败仅告警保留原 NDVI).

    无裁剪输出时不会被调用, NDVI 保持原生影像范围。
    """
    try:
        from aqmi_ms.utils.gdal import (
            compute_ndvi_raster_via_venv,
            default_ndvi_output_path,
        )

        ndvi_path = default_ndvi_output_path(export_abs)
        print("\nNDVI 跟随裁剪范围: 从裁剪成品重算...")
        print(f"  输入: {crop_output}")
        print(f"  输出: {ndvi_path}")
        compute_ndvi_raster_via_venv(crop_output, ndvi_path)
        print("✓ ms_ndvi.tif 已按裁剪范围更新")
    except Exception as e:
        print(f"警告: 裁剪范围 NDVI 重算失败, 保留原生范围 ms_ndvi.tif: {e}")


def main():
    parser = argparse.ArgumentParser(
        description="Pipeline + Smart Crop combined",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  metashape.exe -r pipeline_with_crop.py <photos_folder> --export-path <tif> --crop-extra-top-px 600 --crop-extra-bottom-px -100 --crop-extra-left-px 500 --crop-extra-right-px 200
        """,
    )

    # ---- Pipeline args ----
    parser.add_argument("photos_folder", help="Multispectral photos folder")
    parser.add_argument("--export-path", required=True, help="TIFF export path")
    parser.add_argument("--report-project-name", help="Report project name (optional)")
    parser.add_argument("--metashape-language", default=DEFAULT_METASHAPE_LANGUAGE)
    parser.add_argument("--skip-calibrate-reflectance", action="store_true")
    parser.add_argument("--skip-normalize-reflectance", action="store_true")
    parser.add_argument("--reflectance-divisor", type=int, default=32768)
    parser.add_argument("--ms-bands", type=str, default="1,2,3,4")
    parser.add_argument("--keep-project", action="store_true")
    parser.add_argument("--match-downscale", type=int, default=None,
                        help="照片匹配分辨率档位; 缺省1(High)")
    parser.add_argument("--depth-downscale", type=int, default=None,
                        help="深度图分辨率档位; 缺省2(High)")
    parser.add_argument("--workitem-size-cameras", type=int, default=None,
                        help="匹配/深度图单任务相机数上限(Metashape 2.1+), 降低可省内存")
    parser.add_argument("--refine-seamlines", action=argparse.BooleanOptionalAction,
                        default=None,
                        help="接缝线优化(多光谱默认关闭: multiplane 开启实测报 Empty orthomosaic)")
    parser.add_argument("--build-pyramids", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="为最终产物构建外置金字塔(.ovr)，加快ArcMap打开 "
                             "(默认开启)")
    parser.add_argument("--resume-project", default=None,
                        help="断点恢复: 已保存的 .psx 工程路径; 自动检测已完成阶段并逐级跳过")
    parser.add_argument("--epsg", default=None,
                        help="数字=显式EPSG; cgcs2000=自动CGCS2000三度带; wgs84/utm=自动UTM; 缺省不重投影")
    parser.add_argument("--no-crop", action="store_true",
                        help="跳过智能裁剪阶段，只保留未裁剪正射成果")

    # ---- Smart crop args ----
    parser.add_argument("--crop-output", "-o", help="Cropped TIFF output path")
    parser.add_argument("--ndvi-follow-crop", action="store_true",
                        help="NDVI 跟随裁剪范围: 裁剪成功后按裁剪成品重算并覆盖 "
                             "ms_ndvi.tif; 未裁剪/跳过裁剪时保持原生范围(默认)")
    parser.add_argument("--confidence-threshold", "-c", type=float, default=0.05,
                        help="中心生长停止阈值: 行/列密度均值低于该值即停止外扩; "
                             "值越小窗口越大裁得越少 (默认0.05)")
    parser.add_argument("--confidence-threshold-top", type=float, default=None)
    parser.add_argument("--confidence-threshold-bottom", type=float, default=None)
    parser.add_argument("--confidence-threshold-left", type=float, default=None)
    parser.add_argument("--confidence-threshold-right", type=float, default=None)
    parser.add_argument("--min-coverage", type=float, default=0.85)
    parser.add_argument("--min-coverage-row", type=float, default=0.85)
    parser.add_argument("--min-coverage-col", type=float, default=0.80)
    parser.add_argument("--cell-size", type=float, default=2.0)
    parser.add_argument("--min-margin-px", type=int, default=2)
    parser.add_argument("--max-margin-m", type=float, default=20.0)
    # Pixel-based crop (recommended)
    # 默认外扩留边(负=外扩): 上下 1000 / 左右 1200 像素, 与可见光
    # 后处理 crop_margins(上/下800/左/右1200)同思路; 传 0 可关闭
    parser.add_argument("--crop-extra-top-px", type=int, default=-1000,
                        help="上边硬裁像素(正=内缩, 负=外扩), 默认 -1000")
    parser.add_argument("--crop-extra-bottom-px", type=int, default=-1000,
                        help="下边硬裁像素(正=内缩, 负=外扩), 默认 -1000")
    parser.add_argument("--crop-extra-left-px", type=int, default=-1200,
                        help="左边硬裁像素(正=内缩, 负=外扩), 默认 -1200")
    parser.add_argument("--crop-extra-right-px", type=int, default=-1200,
                        help="右边硬裁像素(正=内缩, 负=外扩), 默认 -1200")
    parser.add_argument(
        "--weak-edge-inset-px",
        type=int,
        default=300,
        help="外扩后仍相对原正射四周至少内缩这么多像素, 防止弱边扩回"
             "(默认 300; 0=关闭)",
    )
    # Metre-based crop (fallback)
    parser.add_argument("--crop-extra-top", type=float, default=0.0)
    parser.add_argument("--crop-extra-bottom", type=float, default=0.0)
    parser.add_argument("--crop-extra-left", type=float, default=0.0)
    parser.add_argument("--crop-extra-right", type=float, default=0.0)
    # Footprint-gated crop mode
    parser.add_argument(
        "--mode",
        choices=["auto", "rect"],
        default="auto",
        help="auto/rect: density crop followed by edge NoData cleanup; "
             "both modes then apply edge NoData cleanup",
    )
    parser.add_argument("--mask-threshold", type=float, default=0.15)
    parser.add_argument("--rect-threshold", type=float, default=0.95)

    parser.add_argument("--no-dense", action="store_false", dest="use_dense")
    parser.add_argument("--max-points", type=int, default=500_000)
    parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    overall = StageTimer("多光谱全流程(正射+裁剪)")

    # ---- 1. Run pipeline ----
    print("\n" + "=" * 60)
    print("PHASE 1: Pipeline (generate orthomosaic)")
    print("=" * 60)

    ms_band_indices = None
    if args.ms_bands:
        try:
            ms_band_indices = [int(b.strip()) for b in args.ms_bands.split(",") if b.strip()]
        except ValueError:
            print(f"WARNING: invalid --ms-bands: {args.ms_bands}, using default [1,2,3,4]")

    # Always keep project so smart crop can read points from it
    overall.start("PHASE 1: 正射处理管线")
    t_phase1 = time.perf_counter()
    pipeline_ok = pipeline_noninteract(
        args.photos_folder,
        args.export_path,
        report_project_name=args.report_project_name,
        metashape_language=args.metashape_language,
        skip_calibrate_reflectance=args.skip_calibrate_reflectance,
        skip_normalize_reflectance=args.skip_normalize_reflectance,
        reflectance_normalization_divisor=args.reflectance_divisor,
        ms_band_indices=ms_band_indices,
        keep_project=True,  # force keep for crop
        match_downscale=args.match_downscale,
        depth_downscale=args.depth_downscale,
        workitem_size_cameras=args.workitem_size_cameras,
        refine_seamlines=args.refine_seamlines,
        export_epsg=args.epsg,
        resume_project=args.resume_project,
    )
    phase1_seconds = time.perf_counter() - t_phase1
    print(f"\nPHASE 1 用时: {_format_duration(phase1_seconds)}")

    if not pipeline_ok:
        print("\nERROR: Pipeline failed, skipping crop")
        overall.summary()
        sys.exit(1)

    # ---- 2. Run smart crop ----
    export_abs = os.path.abspath(args.export_path)
    if args.no_crop:
        print("\n跳过裁剪 (--no-crop)：保留未裁剪正射成果")
        print(f"Final output: {export_abs}")
        _finalize_ms_pyramids(export_abs, None, args.build_pyramids)
        overall.summary()
        sys.exit(0)

    print("\n" + "=" * 60)
    print("PHASE 2: Smart Crop")
    print("=" * 60)

    # Project dir is the same folder as the export
    project_dir = os.path.dirname(export_abs)

    # 显式定位多光谱工程文件: 输出目录可能混有可见光管线留下的
    # 08_orthomosaic_final.psx 等, 交给目录自动搜索会选错工程
    if args.resume_project and os.path.isfile(args.resume_project):
        crop_project = args.resume_project
    else:
        crop_project = os.path.join(project_dir, "multispectral_project.psx")
        if not os.path.isfile(crop_project):
            crop_project = project_dir  # 回退到目录, 由 _resolve_project 处理

    crop_output = args.crop_output
    if crop_output is None:
        base, ext = os.path.splitext(export_abs)
        crop_output = f"{base}_cropped{ext or '.tif'}"

    overall.start("PHASE 2: 智能裁剪")
    t_phase2 = time.perf_counter()
    crop_status = run_smart_crop(
        project_path=crop_project,
        input_tiff=export_abs,
        output_tiff=crop_output,
        cell_size=args.cell_size,
        confidence_threshold=args.confidence_threshold,
        confidence_threshold_top=args.confidence_threshold_top,
        confidence_threshold_bottom=args.confidence_threshold_bottom,
        confidence_threshold_left=args.confidence_threshold_left,
        confidence_threshold_right=args.confidence_threshold_right,
        min_coverage=args.min_coverage,
        min_coverage_row=args.min_coverage_row,
        min_coverage_col=args.min_coverage_col,
        min_margin_px=args.min_margin_px,
        max_margin_m=args.max_margin_m,
        crop_extra_top=args.crop_extra_top,
        crop_extra_bottom=args.crop_extra_bottom,
        crop_extra_left=args.crop_extra_left,
        crop_extra_right=args.crop_extra_right,
        crop_extra_top_px=args.crop_extra_top_px,
        crop_extra_bottom_px=args.crop_extra_bottom_px,
        crop_extra_left_px=args.crop_extra_left_px,
        crop_extra_right_px=args.crop_extra_right_px,
        weak_edge_inset_px=args.weak_edge_inset_px,
        crop_mode=args.mode,
        mask_threshold=args.mask_threshold,
        rect_threshold=args.rect_threshold,
        use_dense=args.use_dense,
        max_points=args.max_points,
        dry_run=args.dry_run,
    )
    phase2_seconds = time.perf_counter() - t_phase2
    print(f"\nPHASE 2 用时: {_format_duration(phase2_seconds)}")

    if crop_status == "skipped":
        print("\n跳过裁剪：测区不是轴对齐矩形，保留原始正射成果")
        print(f"Final output: {export_abs}")
        _finalize_ms_pyramids(export_abs, None, args.build_pyramids)
        overall.summary()
        sys.exit(0)
    if crop_status == "cropped":
        if args.ndvi_follow_crop:
            _recompute_ndvi_follow_crop(export_abs, crop_output)
        print(f"\nFinal output: {crop_output}")
        _finalize_ms_pyramids(export_abs, crop_output, args.build_pyramids)
        overall.summary()
        sys.exit(0)

    print("\nERROR: Smart crop failed")
    overall.summary()
    sys.exit(1)


if __name__ == "__main__":
    main()
