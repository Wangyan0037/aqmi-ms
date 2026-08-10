#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Image-based Smart ROI crop — no Metashape dependency.

Analyses the exported 4-band multispectral TIFF directly:
  1. Reads band-1 at overview resolution → valid-data mask on analysis grid
  2. Finds the largest connected component (main data body)
  3. Fits the maximum-coverage axis-aligned rectangle
  4. Applies adaptive safety margin (GSD × edge confidence)
  5. Crops with GDAL → all bands strictly synchronised

Performance: uses GDAL overviews + vectorised numpy/scipy.
Typical runtime < 5 s for a 20 000 × 20 000 px, 4-band Float32 TIFF.

Usage (with venv Python)::

    .venv/Scripts/python.exe run_smart_crop_image.py ortho.tif
    .venv/Scripts/python.exe run_smart_crop_image.py ortho.tif -o cropped.tif
"""

import argparse
import math
import os
import sys
import time
from typing import Dict, Optional, Tuple

# --- project root on sys.path -------------------------------------------------
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# --- GDAL DLL environment (before osgeo.gdal import) ---------------------------
# On Windows the bundled GDAL directory contains DLLs that must be on PATH.
# Skip the plugins folder if it contains broken drivers (e.g. FITS).
from aqmi_ms.utils.gdal import build_gdal_runtime_env
_gdal_env = build_gdal_runtime_env()
for _key, _val in _gdal_env.items():
    if _key == "PATH":
        os.environ["PATH"] = _val
    elif _key in ("GDAL_DATA", "PROJ_LIB"):
        os.environ[_key] = _val
    # intentionally skip GDAL_DRIVER_PATH — GeoTIFF is a built-in driver

# Suppress GDAL driver-load warnings (e.g. FITS) on stderr
os.environ.setdefault("GDAL_SKIP", "FITS")
os.environ.setdefault("CPL_LOG_ERRORS", "OFF")

import numpy as np

try:
    from scipy import ndimage
except ImportError:
    sys.exit("scipy is required.  Install: pip install scipy")

try:
    from osgeo import gdal
except ImportError:
    sys.exit("GDAL is required.  Install: pip install gdal")

# Silence GDAL error messages that would otherwise print to stderr
gdal.PushErrorHandler("CPLQuietErrorHandler")


# ======================================================================
# Step 1: Read TIFF metadata + build mask at overview resolution
# ======================================================================

def read_tiff_metadata(tiff_path: str) -> Dict:
    """Open a GeoTIFF and return metadata without loading pixel data."""
    ds = gdal.Open(tiff_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Cannot open: {tiff_path}")

    gt = ds.GetGeoTransform()
    w = ds.RasterXSize
    h = ds.RasterYSize
    b = ds.RasterCount
    ds = None

    gsd = (abs(gt[1]) + abs(gt[5])) / 2.0
    print(f"  {w}×{h} px  {b} bands  GSD={gsd:.4f} m/px  "
          f"size={w*h*b*4/(1024**3):.2f} GiB (Float32)")

    return {
        "geotransform": gt, "width": w, "height": h,
        "bands": b, "gsd": gsd, "path": tiff_path,
    }


def build_grid_mask(
    tiff_path: str,
    grid_rows: int,
    grid_cols: int,
    min_valid_bands: int = 3,
    nodata_threshold: float = 1e-6,
) -> np.ndarray:
    """Build a down-sampled valid-data mask by reading bands at overview level.

    Each pixel in the returned grid is the fraction of sub-pixels that are
    valid (0.0–1.0).  GDAL's internal overview / decimated read avoids
    loading the full-resolution raster into memory.
    """
    ds = gdal.Open(tiff_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Cannot open: {tiff_path}")

    bands = ds.RasterCount
    bands_to_check = min(bands, 4)  # G, R, RE, NIR

    # Read each band decimated to the analysis grid dimensions.
    # GDAL handles overview selection internally.
    valid_sum = np.zeros((grid_rows, grid_cols), dtype=np.float64)

    for b_idx in range(1, bands_to_check + 1):
        band = ds.GetRasterBand(b_idx)
        arr = band.ReadAsArray(buf_xsize=grid_cols, buf_ysize=grid_rows)
        if arr is None:
            continue
        arr = arr.astype(np.float64)
        valid_sum += (arr > nodata_threshold).astype(np.float64)

    ds = None

    # Fraction of bands that are valid per grid cell
    grid = valid_sum / float(bands_to_check)

    # For the mask we require `min_valid_bands` out of `bands_to_check`
    # → threshold in [0,1] fraction space
    fraction_threshold = min_valid_bands / float(bands_to_check)
    mask = grid >= fraction_threshold

    total = grid_rows * grid_cols
    valid_pct = 100.0 * mask.sum() / max(1, total)
    print(f"  Grid {grid_rows}×{grid_cols}, valid={mask.sum()}/{total} "
          f"({valid_pct:.1f}%)  (≥{min_valid_bands}/{bands_to_check} bands)")

    return grid  # return the fractional grid, not the binary mask


# ======================================================================
# Step 2: Connectivity → main data body
# ======================================================================

def find_main_body(
    grid: np.ndarray,
    threshold: float = 0.15,
    min_area_ratio: float = 0.01,
) -> np.ndarray:
    """Binarise the grid, label connected components, keep the largest."""
    total = grid.size

    raw = grid >= threshold
    pct = 100.0 * raw.sum() / max(1, total)
    print(f"  Threshold ≥{threshold}: {raw.sum()}/{total} cells ({pct:.1f}%)")

    if not raw.any():
        return np.ones(grid.shape, dtype=bool)

    se = np.ones((3, 3), dtype=bool)
    mask = ndimage.binary_closing(raw, se, iterations=1)
    mask = ndimage.binary_opening(mask, se, iterations=1)

    labeled, n_features = ndimage.label(mask)
    if n_features == 0:
        return mask

    sizes = ndimage.sum(np.ones_like(mask, dtype=int), labeled,
                        index=range(1, n_features + 1))
    min_cells = max(1, int(total * min_area_ratio))

    keep_labels = [i + 1 for i, s in enumerate(sizes) if s >= min_cells]
    kept = np.isin(labeled, keep_labels)

    if not kept.any():
        largest = int(np.argmax(sizes)) + 1
        kept = labeled == largest

    kept = ndimage.binary_fill_holes(kept)
    kept = ndimage.binary_opening(kept, se, iterations=1)

    print(f"  Components: {n_features} → {len(keep_labels)} kept "
          f"(largest={sizes[max(keep_labels)-1 if keep_labels else 0]:,} cells)")

    return kept


# ======================================================================
# Step 3: Maximum-coverage rectangle
# ======================================================================

def _largest_rect_in_histogram(heights: np.ndarray) -> Tuple[int, int, int, int]:
    """O(n) stack algorithm. Returns (area, left, right, height)."""
    n = len(heights)
    stack = []
    best = (0, 0, 0, 0)
    for i in range(n + 1):
        h = heights[i] if i < n else 0
        while stack and heights[stack[-1]] > h:
            height = heights[stack.pop()]
            left = stack[-1] if stack else -1
            width = i - left - 1
            area = width * height
            if area > best[0]:
                best = (area, left + 1, i - 1, height)
        stack.append(i)
    return best


def find_max_rect(
    valid_mask: np.ndarray,
    min_coverage: float = 0.85,
) -> Dict:
    """Maximum-area rectangle in binary mask with coverage ≥ min_coverage.

    Uses the classic O(R×C) histogram-based algorithm: for each row we
    maintain a column-wise histogram of consecutive valid cells and find
    the largest rectangle that ends at that row.
    """
    R, C = valid_mask.shape
    heights = np.zeros(C, dtype=np.int32)
    best_area = 0
    best_rect = (0, 0, 0, 0)

    for r in range(R):
        # Update column heights (vectorised)
        heights = np.where(valid_mask[r], heights + 1, 0)

        area, c_min, c_max, height = _largest_rect_in_histogram(heights)
        if area > best_area:
            r_min = r - height + 1
            r_max = r
            patch = valid_mask[r_min:r_max + 1, c_min:c_max + 1]
            cov = float(patch.mean()) if patch.size > 0 else 0.0
            if cov >= min_coverage:
                best_area = area
                best_rect = (r_min, r_max, c_min, c_max)

    r_min, r_max, c_min, c_max = best_rect

    if best_area == 0:
        # Fallback: AABB of valid region
        rows_with = np.any(valid_mask, axis=1)
        cols_with = np.any(valid_mask, axis=0)
        r_min = int(np.where(rows_with)[0][0]) if rows_with.any() else 0
        r_max = int(np.where(rows_with)[0][-1]) if rows_with.any() else R - 1
        c_min = int(np.where(cols_with)[0][0]) if cols_with.any() else 0
        c_max = int(np.where(cols_with)[0][-1]) if cols_with.any() else C - 1
    else:
        # Greedy EXPAND (not shift) while maintaining coverage
        improved = True
        while improved:
            improved = False
            # Expand each direction independently
            expansions = [
                (r_min - 1, r_max, c_min, c_max),      # top
                (r_min, r_max + 1, c_min, c_max),      # bottom
                (r_min, r_max, c_min - 1, c_max),      # left
                (r_min, r_max, c_min, c_max + 1),      # right
            ]
            for nr_min, nr_max, nc_min, nc_max in expansions:
                if (0 <= nr_min <= nr_max < R and 0 <= nc_min <= nc_max < C):
                    patch = valid_mask[nr_min:nr_max + 1, nc_min:nc_max + 1]
                    if float(patch.mean()) >= min_coverage:
                        r_min, r_max, c_min, c_max = nr_min, nr_max, nc_min, nc_max
                        improved = True
                        break  # restart: try all directions with new rect

    w, h = c_max - c_min + 1, r_max - r_min + 1
    cov = float(valid_mask[r_min:r_max + 1, c_min:c_max + 1].mean())
    print(f"  Rect: rows[{r_min},{r_max}] cols[{c_min},{c_max}] "
          f"({w}×{h} cells)  coverage={cov:.1%}")
    return {"row_min": r_min, "row_max": r_max,
            "col_min": c_min, "col_max": c_max,
            "coverage": cov, "area_cells": w * h}


# ======================================================================
# Step 4: Adaptive safety margin
# ======================================================================

def adaptive_margin_cells(
    grid: np.ndarray,
    grid_rect: Dict,
    gsd: float,
    grid_cell_pixels: float,
    min_margin_px: int = 2,
    max_margin_metres: float = 20.0,
) -> float:
    """Adaptive margin in **grid-cell units** derived from edge confidence."""
    r_min, r_max = grid_rect["row_min"], grid_rect["row_max"]
    c_min, c_max = grid_rect["col_min"], grid_rect["col_max"]
    R, C = grid.shape

    # Collect confidence values along the four edges
    edge_parts = []
    if r_min > 0:
        edge_parts.append(grid[r_min - 1, c_min:c_max + 1].ravel())
    if r_max < R - 1:
        edge_parts.append(grid[r_max + 1, c_min:c_max + 1].ravel())
    if c_min > 0:
        edge_parts.append(grid[r_min:r_max + 1, c_min - 1].ravel())
    if c_max < C - 1:
        edge_parts.append(grid[r_min:r_max + 1, c_max + 1].ravel())

    if edge_parts:
        edge_conf = float(np.mean(np.concatenate(edge_parts)))
    else:
        edge_conf = 0.5

    # High confidence → small margin; low confidence → large margin
    margin_px = max(min_margin_px, int(math.ceil(1.0 / max(0.01, edge_conf))))
    margin_m = gsd * margin_px
    margin_m = min(max_margin_metres, max(gsd * min_margin_px, margin_m))
    margin_cells = margin_m / (gsd * grid_cell_pixels)

    print(f"  Margin: edge_conf={edge_conf:.3f} → {margin_px} px = "
          f"{margin_m:.2f} m = {margin_cells:.1f} grid cells")
    return margin_cells


# ======================================================================
# Step 5: Grid rect → pixel rect → projwin → GDAL crop
# ======================================================================

def grid_rect_to_projwin(
    grid_rect: Dict,
    grid_rows: int,
    grid_cols: int,
    img_height: int,
    img_width: int,
    geotransform: Tuple[float, ...],
    margin_cells: float,
) -> Tuple[float, float, float, float]:
    """Convert a grid-space rectangle (+ margin) to a GDAL -projwin."""
    row_edges = np.linspace(0, img_height, grid_rows + 1)
    col_edges = np.linspace(0, img_width, grid_cols + 1)

    r_min = int(row_edges[max(0, int(grid_rect["row_min"] - margin_cells))])
    r_max = int(row_edges[min(grid_rows, int(grid_rect["row_max"] + 1 + margin_cells))])
    c_min = int(col_edges[max(0, int(grid_rect["col_min"] - margin_cells))])
    c_max = int(col_edges[min(grid_cols, int(grid_rect["col_max"] + 1 + margin_cells))])

    r_min = max(0, r_min)
    r_max = min(img_height - 1, r_max)
    c_min = max(0, c_min)
    c_max = min(img_width - 1, c_max)

    gt = geotransform
    ulx = gt[0] + c_min * gt[1]
    uly = gt[3] + r_min * gt[5]
    lrx = gt[0] + (c_max + 1) * gt[1]
    lry = gt[3] + (r_max + 1) * gt[5]

    print(f"  Pixel rect: rows[{r_min},{r_max}] cols[{c_min},{c_max}] "
          f"({c_max-c_min+1}×{r_max-r_min+1} px)")
    return ulx, uly, lrx, lry


def crop_with_gdal(
    input_tiff: str,
    output_tiff: str,
    projwin: Tuple[float, float, float, float],
) -> None:
    """Crop via ``gdal_translate -projwin``."""
    import subprocess

    from aqmi_ms.utils.gdal import (
        build_gdal_runtime_env,
        find_gdal_translate_executable,
        _validate_output_file,
    )

    exe = find_gdal_translate_executable()
    if exe is None:
        raise RuntimeError("gdal_translate not found")

    ulx, uly, lrx, lry = projwin
    cmd = [
        exe,
        "-of", "GTiff",
        "-co", "TILED=YES", "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
        "-projwin", str(ulx), str(uly), str(lrx), str(lry),
        input_tiff, output_tiff,
    ]

    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        env=build_gdal_runtime_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"gdal_translate failed: "
            f"{result.stderr.decode('utf-8', errors='replace')}"
        )
    _validate_output_file(output_tiff)

    in_mb = os.path.getsize(input_tiff) / (1024 * 1024)
    out_mb = os.path.getsize(output_tiff) / (1024 * 1024)
    print(f"  {in_mb:.1f} MB → {out_mb:.1f} MB")


# ======================================================================
# Top-level
# ======================================================================

def smart_crop_image(
    input_tiff: str,
    output_tiff: Optional[str] = None,
    grid_cells: int = 200,
    min_valid_bands: int = 3,
    nodata_threshold: float = 1e-6,
    confidence_threshold: float = 0.15,
    min_coverage: float = 0.85,
    min_margin_px: int = 2,
    max_margin_metres: float = 20.0,
    dry_run: bool = False,
) -> Optional[str]:
    """End-to-end image-based Smart ROI crop.

    Returns the output path on success, or None on failure.
    """
    print("=" * 60)
    print("Smart ROI Crop — Image-based")
    print("=" * 60)

    if output_tiff is None:
        base, ext = os.path.splitext(input_tiff)
        output_tiff = f"{base}_cropped{ext or '.tif'}"

    t_start = time.time()

    # --- 1. Metadata ---
    print("\n[1/5] Reading metadata ...")
    meta = read_tiff_metadata(input_tiff)
    width, height = meta["width"], meta["height"]
    gsd = meta["gsd"]

    # --- 2. Build grid mask (overview-based, fast) ---
    print("\n[2/5] Building valid-data mask on analysis grid ...")
    grid_rows = min(grid_cells, height)
    grid_cols = min(grid_cells, width)
    aspect = width / max(1, height)
    if aspect > 1.0:
        grid_cols = min(grid_cells, width)
        grid_rows = max(10, int(grid_cols / aspect))
    else:
        grid_rows = min(grid_cells, height)
        grid_cols = max(10, int(grid_rows * aspect))

    grid = build_grid_mask(
        input_tiff, grid_rows, grid_cols,
        min_valid_bands=min_valid_bands,
        nodata_threshold=nodata_threshold,
    )

    # --- 3. Connectivity → main body → max rect ---
    print("\n[3/5] Connectivity + maximum-coverage rectangle ...")
    valid_mask = find_main_body(grid, threshold=confidence_threshold)
    grid_rect = find_max_rect(valid_mask, min_coverage=min_coverage)

    # --- 4. Adaptive margin + projwin ---
    print("\n[4/5] Adaptive margin + crop window ...")
    cell_pixels = height / float(grid_rows)
    margin_cells = adaptive_margin_cells(
        grid, grid_rect, gsd, cell_pixels,
        min_margin_px=min_margin_px,
        max_margin_metres=max_margin_metres,
    )
    projwin = grid_rect_to_projwin(
        grid_rect, grid_rows, grid_cols,
        height, width, meta["geotransform"], margin_cells,
    )
    print(f"  ProjWin: {projwin[0]:.8f} {projwin[1]:.8f} "
          f"{projwin[2]:.8f} {projwin[3]:.8f}")

    if dry_run:
        elapsed = time.time() - t_start
        print(f"\n  [DRY RUN] elapsed {elapsed:.1f}s — would write: {output_tiff}")
        return output_tiff

    # --- 5. GDAL crop ---
    print("\n[5/5] GDAL crop ...")
    out_dir = os.path.dirname(output_tiff)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    crop_with_gdal(input_tiff, output_tiff, projwin)

    elapsed = time.time() - t_start
    print(f"\n{'=' * 60}")
    print(f"Done: {output_tiff}  ({elapsed:.1f}s)")
    print(f"{'=' * 60}")
    return output_tiff


# ======================================================================
# CLI
# ======================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Image-based Smart ROI crop (no Metashape required)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python run_smart_crop_image.py ortho.tif
  python run_smart_crop_image.py ortho.tif -o cropped.tif --dry-run
  python run_smart_crop_image.py ortho.tif --grid-cells 300 --min-coverage 0.90
        """,
    )
    parser.add_argument("input", help="4-band multispectral GeoTIFF")
    parser.add_argument("--output", "-o",
                        help="Output path (default: <input>_cropped.tif)")
    parser.add_argument("--grid-cells", type=int, default=200,
                        help="Analysis grid size (default: 200)")
    parser.add_argument("--min-valid-bands", type=int, default=3,
                        help="Minimum valid bands per pixel (default: 3)")
    parser.add_argument("--nodata-threshold", type=float, default=1e-6,
                        help="Values ≤ threshold = nodata (default: 1e-6)")
    parser.add_argument("--confidence-threshold", type=float, default=0.15,
                        help="Grid cell validity threshold (default: 0.15)")
    parser.add_argument("--min-coverage", type=float, default=0.85,
                        help="Min valid fraction in rect (default: 0.85)")
    parser.add_argument("--min-margin-px", type=int, default=2,
                        help="Min margin in pixels (default: 2)")
    parser.add_argument("--max-margin-metres", type=float, default=20.0,
                        help="Max margin in metres (default: 20)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Compute extent without writing output")

    args = parser.parse_args()

    result = smart_crop_image(
        input_tiff=args.input,
        output_tiff=args.output,
        grid_cells=args.grid_cells,
        min_valid_bands=args.min_valid_bands,
        nodata_threshold=args.nodata_threshold,
        confidence_threshold=args.confidence_threshold,
        min_coverage=args.min_coverage,
        min_margin_px=args.min_margin_px,
        max_margin_metres=args.max_margin_metres,
        dry_run=args.dry_run,
    )

    sys.exit(0 if result else 1)
