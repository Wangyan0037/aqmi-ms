#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Smart Crop runner — Metashape side.

Extracts dense/sparse point-cloud coordinates from a Metashape project,
writes them to a temporary text file, then delegates the heavy analysis
and GDAL cropping to ``run_smart_crop_worker.py`` running under the
project's venv Python (which has numpy, scipy, and GDAL).

Usage::

    metashape.exe -r run_smart_crop.py project.psx ortho.tif
    metashape.exe -r run_smart_crop.py project.psx ortho.tif -o cropped.tif
    metashape.exe -r run_smart_crop.py output_folder/              # auto-detect
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time


def _ensure_project_root_on_path():
    project_root = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..")
    )
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    return project_root


_project_root = _ensure_project_root_on_path()

import Metashape


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

def _resolve_project(path: str) -> str:
    if os.path.isfile(path) and path.lower().endswith(".psx"):
        return os.path.abspath(path)
    if os.path.isdir(path):
        for name in os.listdir(path):
            if name.lower().endswith(".psx"):
                return os.path.abspath(os.path.join(path, name))
        # Try default name
        candidate = os.path.join(path, "multispectral_project.psx")
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    raise FileNotFoundError(f"No .psx found in/at: {path}")


def _resolve_tiff(path: str) -> str:
    if os.path.isfile(path) and path.lower().endswith((".tif", ".tiff")):
        return os.path.abspath(path)
    if os.path.isdir(path):
        tiffs = sorted(
            [os.path.join(path, n) for n in os.listdir(path)
             if n.lower().endswith((".tif", ".tiff"))],
            key=os.path.getmtime, reverse=True,
        )
        if tiffs:
            return os.path.abspath(tiffs[0])
    raise FileNotFoundError(f"No .tif found in/at: {path}")


def _find_venv_python(project_root: str) -> str:
    """Locate the venv Python executable."""
    candidates = [
        os.path.join(project_root, ".venv", "Scripts", "python.exe"),
        os.path.join(project_root, ".venv", "bin", "python3"),
        os.path.join(project_root, ".venv", "bin", "python"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return os.path.abspath(c)

    # Fallback: just try "python"
    return "python"


# ---------------------------------------------------------------------------
# Point extraction (Metashape API only, no numpy needed here)
# ---------------------------------------------------------------------------

def _extract_dense_points(chunk, max_points=500_000):
    """Extract dense point cloud → list of (x, y, z) tuples."""
    pc = getattr(chunk, "point_cloud", None)
    if pc is None:
        return None
    try:
        if hasattr(pc, "point_count") and pc.point_count == 0:
            return None
    except Exception:
        pass

    reader = None
    try:
        reader = Metashape.PointCloud.Reader()
        reader.open(pc)
        pts = []
        step = 200_000
        while len(pts) < max_points:
            batch = reader.read(step)
            if len(batch) == 0:
                break
            for p in batch:
                pts.append((float(p.position.x),
                            float(p.position.y),
                            float(p.position.z)))
            if len(pts) >= max_points:
                break
        reader.close()
        reader = None
        return pts
    except Exception as exc:
        print(f"  Warning: dense cloud read failed: {exc}")
        return None
    finally:
        if reader is not None:
            reader = None


def _extract_tie_points(chunk, max_points=500_000):
    """Extract sparse tie points → list of (x, y, z) tuples."""
    tp = getattr(chunk, "tie_points", None)
    if tp is None:
        return None
    points = getattr(tp, "points", None)
    if points is None or len(points) == 0:
        return None

    pts = []
    for pt in points:
        if not pt.valid:
            continue
        c = getattr(pt, "coord", None)
        if c is not None:
            pts.append((float(c.x), float(c.y), float(c.z)))
            if len(pts) >= max_points:
                break
    return pts if pts else None


def _subsample(pts, max_n):
    """Deterministic sub-sampling (every n-th point)."""
    if len(pts) <= max_n:
        return pts
    step = len(pts) // max_n
    return [pts[i] for i in range(0, len(pts), max(1, step))][:max_n]


def _get_chunk_crs_info(chunk):
    """Return (epsg_code, is_geographic) from chunk CRS.

    Tries to read Metashape CRS properties.  The final decision is deferred
    to the worker, which can inspect actual coordinate magnitudes as a
    cross-check (chunk CRS does not always match internal point coords).
    """
    crs = getattr(chunk, "crs", None)
    if crs is None:
        crs = getattr(chunk, "camera_crs", None)

    epsg = None
    is_geo = False
    if crs is not None:
        # --- Parse EPSG code from authority string ---
        try:
            auth = str(getattr(crs, "authority", ""))
            if "EPSG" in auth.upper():
                parts = auth.replace("::", ":").split(":")
                for i, p in enumerate(parts):
                    if p.upper() == "EPSG" and i + 1 < len(parts):
                        epsg = int(parts[i + 1])
                        break
        except Exception:
            pass

        # --- Try Metashape CRS property ---
        for attr in ("geographic", "is_geographic", "isGeographic"):
            try:
                val = getattr(crs, attr, None)
                if val is not None:
                    is_geo = bool(val)
                    break
            except Exception:
                continue

    return epsg, is_geo


def _write_points_file(filepath, pts, epsg=None, is_geographic=False):
    """Write (x, y, z) tuples as space-separated text with CRS header."""
    with open(filepath, "w", encoding="ascii") as f:
        f.write(f"# epsg={epsg or '?'} geographic={is_geographic}\n")
        for x, y, z in pts:
            f.write(f"{x:.6f} {y:.6f} {z:.4f}\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run_smart_crop(
    project_path: str,
    input_tiff: str,
    output_tiff: str = None,
    cell_size: float = 2.0,
    confidence_threshold: float = 0.02,
    confidence_threshold_top: float = None,
    confidence_threshold_bottom: float = None,
    confidence_threshold_left: float = None,
    confidence_threshold_right: float = None,
    min_coverage: float = 0.85,
    min_coverage_row: float = None,
    min_coverage_col: float = None,
    min_margin_px: int = 2,
    max_margin_m: float = 20.0,
    crop_extra_top: float = 0.0,
    crop_extra_bottom: float = 0.0,
    crop_extra_left: float = 0.0,
    crop_extra_right: float = 0.0,
    crop_extra_top_px: int = 0,
    crop_extra_bottom_px: int = 0,
    crop_extra_left_px: int = 0,
    crop_extra_right_px: int = 0,
    use_dense: bool = True,
    max_points: int = 500_000,
    dry_run: bool = False,
):
    """Extract points from Metashape, delegate to venv worker for analysis+GDAL."""
    project_path = _resolve_project(project_path)
    input_tiff = _resolve_tiff(input_tiff)

    worker_script = os.path.join(
        _project_root, "aqmi_ms", "joint", "run_smart_crop_worker.py",
    )
    if not os.path.isfile(worker_script):
        print(f"ERROR: worker script not found: {worker_script}")
        return False

    venv_python = _find_venv_python(_project_root)
    print(f"Venv Python: {venv_python}")

    doc = None
    tmp_points = None
    try:
        # --- Open Metashape project ---
        print(f"\nLoading project: {project_path}")
        doc = Metashape.Document()
        doc.open(project_path, read_only=True, ignore_lock=True)

        # --- Find a valid chunk ---
        valid_chunk = None
        for i, c in enumerate(doc.chunks):
            has_cloud = getattr(c, "point_cloud", None) is not None
            has_tie = getattr(c, "tie_points", None) is not None
            print(f"  Chunk[{i}]: '{c.label}' cameras={len(c.cameras)} "
                  f"dense={'Y' if has_cloud else 'N'} tie={'Y' if has_tie else 'N'}")
            if has_cloud or has_tie:
                valid_chunk = c
                break

        if valid_chunk is None:
            print("ERROR: No chunk with point cloud or tie points found")
            return False

        # --- Read chunk CRS ---
        epsg, is_geo = _get_chunk_crs_info(valid_chunk)
        print(f"\nChunk CRS: EPSG={epsg}, geographic={is_geo}")

        # --- Extract points ---
        print("\nExtracting point cloud ...")
        pts = None
        source_label = ""
        if use_dense:
            pts = _extract_dense_points(valid_chunk, max_points=max_points)
            source_label = "dense cloud"
        if pts is None:
            pts = _extract_tie_points(valid_chunk, max_points=max_points)
            source_label = "sparse tie points"

        if pts is None or len(pts) < 3:
            print("ERROR: Insufficient points for analysis")
            return False

        pts = _subsample(pts, max_points)
        print(f"  {len(pts):,} points from {source_label}")

        # --- Write points to temp file ---
        tmp_fd, tmp_points = tempfile.mkstemp(
            suffix=".txt", prefix="smart_crop_pts_",
        )
        os.close(tmp_fd)
        _write_points_file(tmp_points, pts, epsg=epsg, is_geographic=is_geo)
        file_mb = os.path.getsize(tmp_points) / 1e6
        print(f"  Saved to: {tmp_points} ({file_mb:.1f} MB)")

        # Release Metashape resources before subprocess
        valid_chunk = None
        doc = None

        # --- Build worker command ---
        cmd = [
            venv_python, worker_script,
            tmp_points,
            input_tiff,
            "--cell-size", str(cell_size),
            "--stop-threshold", str(confidence_threshold),
            "--max-shrink-ratio", str(min_coverage),
            "--min-margin-px", str(min_margin_px),
            "--max-margin-m", str(max_margin_m),
        ]
        if min_coverage_row is not None:
            cmd.extend(["--max-shrink-ratio-row", str(min_coverage_row)])
        if min_coverage_col is not None:
            cmd.extend(["--max-shrink-ratio-col", str(min_coverage_col)])
        if confidence_threshold_top is not None:
            cmd.extend(["--stop-threshold-top", str(confidence_threshold_top)])
        if confidence_threshold_bottom is not None:
            cmd.extend(["--stop-threshold-bottom", str(confidence_threshold_bottom)])
        if confidence_threshold_left is not None:
            cmd.extend(["--stop-threshold-left", str(confidence_threshold_left)])
        if confidence_threshold_right is not None:
            cmd.extend(["--stop-threshold-right", str(confidence_threshold_right)])
        if crop_extra_top != 0:
            cmd.extend(["--crop-extra-top", str(crop_extra_top)])
        if crop_extra_bottom != 0:
            cmd.extend(["--crop-extra-bottom", str(crop_extra_bottom)])
        if crop_extra_left != 0:
            cmd.extend(["--crop-extra-left", str(crop_extra_left)])
        if crop_extra_right != 0:
            cmd.extend(["--crop-extra-right", str(crop_extra_right)])
        if crop_extra_top_px != 0:
            cmd.extend(["--crop-extra-top-px", str(crop_extra_top_px)])
        if crop_extra_bottom_px != 0:
            cmd.extend(["--crop-extra-bottom-px", str(crop_extra_bottom_px)])
        if crop_extra_left_px != 0:
            cmd.extend(["--crop-extra-left-px", str(crop_extra_left_px)])
        if crop_extra_right_px != 0:
            cmd.extend(["--crop-extra-right-px", str(crop_extra_right_px)])
        if output_tiff:
            cmd.extend(["--output", output_tiff])
        if is_geo:
            cmd.append("--is-geo")
        if dry_run:
            cmd.append("--dry-run")

        print(f"\nLaunching worker:\n  {' '.join(cmd)}\n")
        t0 = time.time()

        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )

        # Print worker output
        print(result.stdout)

        elapsed = time.time() - t0
        if result.returncode == 0:
            print(f"\nSmart crop completed successfully ({elapsed:.1f}s)")
            return True
        else:
            print(f"\nWorker failed with code {result.returncode}")
            return False

    except Exception as exc:
        print(f"Smart crop failed: {exc}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        doc = None
        # Clean up temp file
        if tmp_points and os.path.exists(tmp_points):
            try:
                os.remove(tmp_points)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Smart Crop — Metashape point extraction + venv analysis",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  metashape.exe -r run_smart_crop.py project.psx ortho.tif
  metashape.exe -r run_smart_crop.py project.psx ortho.tif -o cropped.tif
  metashape.exe -r run_smart_crop.py output_dir/          # auto-detect
        """,
    )
    parser.add_argument("project", help="Metashape .psx or folder")
    parser.add_argument("tiff", nargs="?", help="Input TIFF or folder")
    parser.add_argument("--output", "-o", help="Output cropped TIFF")
    parser.add_argument("--cell-size", type=float, default=2.0)
    parser.add_argument("--confidence-threshold", "-c", type=float, default=0.15,
                        help="Global stop threshold for centre-growing")
    parser.add_argument("--confidence-threshold-top", type=float, default=None,
                        help="Override stop threshold for top edge (上)")
    parser.add_argument("--confidence-threshold-bottom", type=float, default=None,
                        help="Override stop threshold for bottom edge (下)")
    parser.add_argument("--confidence-threshold-left", type=float, default=None,
                        help="Override stop threshold for left edge (左)")
    parser.add_argument("--confidence-threshold-right", type=float, default=None,
                        help="Override stop threshold for right edge (右)")
    parser.add_argument("--min-coverage", type=float, default=0.85,
                        help="Minimum rect coverage ratio (both axes)")
    parser.add_argument("--min-coverage-row", type=float, default=None,
                        help="Override min-coverage for vertical/row axis (上下)")
    parser.add_argument("--min-coverage-col", type=float, default=None,
                        help="Override min-coverage for horizontal/col axis (左右)")
    parser.add_argument("--min-margin-px", type=int, default=2)
    parser.add_argument("--max-margin-m", type=float, default=20.0)
    parser.add_argument("--crop-extra-top", type=float, default=0.0,
                        help="Hard crop extra metres from top/上 (positive=shrink, negative=expand)")
    parser.add_argument("--crop-extra-bottom", type=float, default=0.0,
                        help="Hard crop extra metres from bottom/下 (positive=shrink, negative=expand)")
    parser.add_argument("--crop-extra-left", type=float, default=0.0,
                        help="Hard crop extra metres from left/左 (positive=shrink, negative=expand)")
    parser.add_argument("--crop-extra-right", type=float, default=0.0,
                        help="Hard crop extra metres from right/右 (positive=shrink, negative=expand)")
    parser.add_argument("--crop-extra-top-px", type=int, default=0,
                        help="Hard crop extra pixels from top/上 (CRS-agnostic)")
    parser.add_argument("--crop-extra-bottom-px", type=int, default=0,
                        help="Hard crop extra pixels from bottom/下")
    parser.add_argument("--crop-extra-left-px", type=int, default=0,
                        help="Hard crop extra pixels from left/左")
    parser.add_argument("--crop-extra-right-px", type=int, default=0,
                        help="Hard crop extra pixels from right/右")
    parser.add_argument("--no-dense", action="store_false", dest="use_dense")
    parser.add_argument("--max-points", type=int, default=500_000)
    parser.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()

    tiff_path = args.tiff
    if tiff_path is None:
        tiff_path = os.path.dirname(_resolve_project(args.project))

    success = run_smart_crop(
        project_path=args.project,
        input_tiff=tiff_path,
        output_tiff=args.output,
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
    sys.exit(0 if success else 1)
