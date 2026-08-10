#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Smart ROI crop runner — standalone CLI for post-pipeline cropping.

Fuses multi-source data (point-cloud density, camera coverage, 4-band
NoData mask) to automatically identify the continuous, stable valid-data
region, fits a maximum-coverage rectangle with adaptive safety margin,
and applies a strictly synchronised 4-band GDAL crop.

Usage::

    metashape.exe -r run_smart_crop.py                          \\
        F:/data/multispectral_project.psx                       \\
        F:/output/ortho_reflectance.tif                         \\
        --output F:/output/ortho_cropped.tif                    \\
        --cell-size 2.0 --ortho-gsd 0.05

If *--output* is omitted, ``<input>_cropped.tif`` is used.
If *--project* is a folder, the script searches for a .psx inside.
"""

import argparse
import os
import sys


def _ensure_project_root_on_path():
    project_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..")
    )
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    return project_root


_ensure_project_root_on_path()

import Metashape


# ---------------------------------------------------------------------------
# Path resolution helpers
# ---------------------------------------------------------------------------

def _resolve_project_path(path: str) -> str:
    if os.path.isfile(path) and path.lower().endswith(".psx"):
        return os.path.abspath(path)
    if os.path.isdir(path):
        candidate = os.path.join(path, "multispectral_project.psx")
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
        for name in os.listdir(path):
            if name.lower().endswith(".psx"):
                return os.path.abspath(os.path.join(path, name))
    raise FileNotFoundError(
        f"Not a valid Metashape project: {path}. "
        "Provide a .psx file or a folder containing one."
    )


def _resolve_tiff_path(path: str) -> str:
    if os.path.isfile(path) and path.lower().endswith((".tif", ".tiff")):
        return os.path.abspath(path)
    if os.path.isdir(path):
        tiffs = sorted(
            [os.path.join(path, n) for n in os.listdir(path)
             if n.lower().endswith((".tif", ".tiff"))],
            key=os.path.getmtime,
            reverse=True,
        )
        if tiffs:
            return os.path.abspath(tiffs[0])
    raise FileNotFoundError(
        f"Input TIFF not found: {path}. Provide a .tif path or a folder."
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run_smart_crop_cli(
    project_path: str,
    input_tiff: str,
    output_tiff: str = None,
    cell_size: float = 2.0,
    ortho_gsd: float = 0.05,
    confidence_threshold: float = 0.15,
    min_coverage: float = 0.85,
    use_dense: bool = True,
    max_points: int = 500_000,
    dry_run: bool = False,
    keep_project: bool = False,
):
    from smart_crop import smart_crop_pipeline

    project_path = _resolve_project_path(project_path)
    input_tiff = _resolve_tiff_path(input_tiff)

    doc = None
    try:
        print(f"\nLoading project: {project_path}")
        doc = Metashape.Document()
        doc.open(project_path, read_only=not keep_project, ignore_lock=True)

        # Find a chunk with point data
        valid_chunk = None
        for i, c in enumerate(doc.chunks):
            print(f"  Chunk[{i}]: '{c.label}' — {len(c.cameras)} cameras")
            has_cloud = getattr(c, "point_cloud", None) is not None
            has_tie = getattr(c, "tie_points", None) is not None
            if has_cloud or has_tie:
                valid_chunk = c
                print(f"    → selected for Smart ROI analysis")
                break

        if valid_chunk is None:
            print("Error: No chunk with point cloud or tie points found")
            return False

        result = smart_crop_pipeline(
            valid_chunk,
            input_tiff=input_tiff,
            output_tiff=output_tiff,
            cell_size=cell_size,
            ortho_gsd=ortho_gsd,
            confidence_threshold=confidence_threshold,
            min_coverage=min_coverage,
            use_dense=use_dense,
            max_points=max_points,
            weights=None,       # use default weights
            dry_run=dry_run,
        )

        if result is None:
            return False

        if keep_project:
            doc.save(project_path)

        return True

    except Exception as exc:
        print(f"Smart crop failed: {exc}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        doc = None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Smart ROI crop — multi-source fusion for clean rectangular output",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  metashape.exe -r run_smart_crop.py project.psx ortho.tif
  metashape.exe -r run_smart_crop.py project.psx ortho.tif -o cropped.tif
  metashape.exe -r run_smart_crop.py output/ output/ --dry-run
  metashape.exe -r run_smart_crop.py proj.psx ortho.tif --ortho-gsd 0.03 --cell-size 1.0
        """,
    )

    parser.add_argument("project", help="Metashape .psx path or folder")
    parser.add_argument("tiff", nargs="?", help="Input TIFF path or folder")
    parser.add_argument("--output", "-o", help="Output cropped TIFF path")
    parser.add_argument("--cell-size", type=float, default=2.0,
                        help="Grid cell size in metres (default: 2.0)")
    parser.add_argument("--ortho-gsd", type=float, default=0.05,
                        help="Orthomosaic GSD in m/px (default: 0.05)")
    parser.add_argument("--confidence-threshold", type=float, default=0.15,
                        help="Confidence binarisation threshold (default: 0.15)")
    parser.add_argument("--min-coverage", type=float, default=0.85,
                        help="Minimum valid fraction in fitted rect (default: 0.85)")
    parser.add_argument("--no-dense", action="store_false", dest="use_dense",
                        help="Use sparse tie points instead of dense cloud")
    parser.add_argument("--max-points", type=int, default=500_000,
                        help="Max points for analysis (default: 500000)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Compute and report extent without writing")
    parser.add_argument("--keep-project", action="store_true",
                        help="Save project after processing")

    args = parser.parse_args()

    tiff_path = args.tiff
    if tiff_path is None:
        tiff_path = os.path.dirname(_resolve_project_path(args.project))

    success = run_smart_crop_cli(
        project_path=args.project,
        input_tiff=tiff_path,
        output_tiff=args.output,
        cell_size=args.cell_size,
        ortho_gsd=args.ortho_gsd,
        confidence_threshold=args.confidence_threshold,
        min_coverage=args.min_coverage,
        use_dense=args.use_dense,
        max_points=args.max_points,
        dry_run=args.dry_run,
        keep_project=args.keep_project,
    )

    sys.exit(0 if success else 1)
