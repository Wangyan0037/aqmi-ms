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

# --- project root on sys.path -------------------------------------------------
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from aqmi_ms.joint.pipeline_noninteract import (
    pipeline_noninteract,
    DEFAULT_METASHAPE_LANGUAGE,
)
from aqmi_ms.joint.run_smart_crop import run_smart_crop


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

    # ---- Smart crop args ----
    parser.add_argument("--crop-output", "-o", help="Cropped TIFF output path")
    parser.add_argument("--confidence-threshold", "-c", type=float, default=0.05)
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
    parser.add_argument("--crop-extra-top-px", type=int, default=0)
    parser.add_argument("--crop-extra-bottom-px", type=int, default=0)
    parser.add_argument("--crop-extra-left-px", type=int, default=0)
    parser.add_argument("--crop-extra-right-px", type=int, default=0)
    # Metre-based crop (fallback)
    parser.add_argument("--crop-extra-top", type=float, default=0.0)
    parser.add_argument("--crop-extra-bottom", type=float, default=0.0)
    parser.add_argument("--crop-extra-left", type=float, default=0.0)
    parser.add_argument("--crop-extra-right", type=float, default=0.0)

    parser.add_argument("--no-dense", action="store_false", dest="use_dense")
    parser.add_argument("--max-points", type=int, default=500_000)
    parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()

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
    )

    if not pipeline_ok:
        print("\nERROR: Pipeline failed, skipping crop")
        sys.exit(1)

    # ---- 2. Run smart crop ----
    print("\n" + "=" * 60)
    print("PHASE 2: Smart Crop")
    print("=" * 60)

    # Resolve export path to absolute; project dir is the same folder
    export_abs = os.path.abspath(args.export_path)
    project_dir = os.path.dirname(export_abs)

    crop_output = args.crop_output
    if crop_output is None:
        base, ext = os.path.splitext(export_abs)
        crop_output = f"{base}_cropped{ext or '.tif'}"

    crop_ok = run_smart_crop(
        project_path=project_dir,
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
        use_dense=args.use_dense,
        max_points=args.max_points,
        dry_run=args.dry_run,
    )

    if crop_ok:
        print(f"\nFinal output: {crop_output}")
        sys.exit(0)
    else:
        print("\nERROR: Smart crop failed")
        sys.exit(1)


if __name__ == "__main__":
    main()
