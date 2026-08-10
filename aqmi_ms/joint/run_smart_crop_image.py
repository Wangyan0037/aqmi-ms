#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Image-based Smart ROI crop — no Metashape dependency.

Analyses the exported 4-band multispectral TIFF directly:
  1. Builds a valid-data mask (pixel valid when ≥ N bands are non-zero)
  2. Downsamples to a coarse grid for efficiency
  3. Finds the largest connected component (main data body)
  4. Fits the maximum-coverage axis-aligned rectangle
  5. Applies adaptive safety margin (GSD × edge confidence)
  6. Crops with GDAL → all 4 bands strictly synchronised

Usage (with venv Python)::

    .venv/Scripts/python.exe run_smart_crop_image.py ortho.tif
    .venv/Scripts/python.exe run_smart_crop_image.py ortho.tif -o cropped.tif
    .venv/Scripts/python.exe run_smart_crop_image.py ortho.tif --dry-run
"""

import argparse
import math
import os
import sys
from typing import Dict, Optional, Tuple

# Ensure project root is on sys.path (same pattern as other scripts)
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# --- GDAL environment MUST be set before importing osgeo.gdal ---
# On Windows the GDAL DLLs (gdal309.dll, proj_9_*.dll, etc.) are bundled
# in a separate directory; we need to add it to PATH first.
from aqmi_ms.utils.gdal import build_gdal_runtime_env
_gdal_env = build_gdal_runtime_env()
for _key, _val in _gdal_env.items():
    if _key in ("PATH", "GDAL_DATA", "PROJ_LIB", "GDAL_DRIVER_PATH"):
        os.environ[_key] = _val

import numpy as np

try:
    from scipy import ndimage
except ImportError:
    ndimage = None
    sys.exit("scipy is required. Install: pip install scipy")

try:
    from osgeo import gdal
except ImportError:
    sys.exit("GDAL is required. Install: pip install gdal")


# ======================================================================
# Step 1: Read TIFF & build valid-data mask
# ======================================================================

def read_multiband_tiff(tiff_path: str) -> Dict:
    """Read a multi-band GeoTIFF and return arrays + metadata."""
    ds = gdal.Open(tiff_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Cannot open: {tiff_path}")

    gt = ds.GetGeoTransform()
    projection = ds.GetProjection()
    width = ds.RasterXSize
    height = ds.RasterYSize
    bands = ds.RasterCount

    print(f"Input: {width}×{height} px, {bands} bands")
    print(f"  GeoTransform: {gt}")
    print(f"  Pixel size: {abs(gt[1]):.4f} × {abs(gt[5]):.4f}")

    # Read all bands into a 3-D array (bands, rows, cols)
    data = None
    for b in range(1, bands + 1):
        arr = ds.GetRasterBand(b).ReadAsArray().astype(np.float64)
        if data is None:
            data = np.zeros((bands, height, width), dtype=np.float64)
        data[b - 1] = arr

    ds = None

    gsd = (abs(gt[1]) + abs(gt[5])) / 2.0

    return {
        "data": data,
        "geotransform": gt,
        "projection": projection,
        "width": width,
        "height": height,
        "bands": bands,
        "gsd": gsd,
        "path": tiff_path,
    }


def build_valid_mask(
    data: np.ndarray,
    min_valid_bands: int = 3,
    nodata_threshold: float = 1e-6,
) -> np.ndarray:
    """Build a binary valid-data mask from multi-band raster data.

    A pixel is *valid* when at least *min_valid_bands* bands have values
    > *nodata_threshold* (i.e. are not pure black / nodata).

    Parameters
    ----------
    data : (bands, rows, cols) ndarray
    min_valid_bands : int
        Minimum number of bands that must have valid data per pixel.
        Default 3 (out of 4) allows minor band-specific dropouts.
    nodata_threshold : float
        Values ≤ this are treated as nodata.

    Returns
    -------
    mask : (rows, cols) bool ndarray
    """
    bands, rows, cols = data.shape

    # Per-band validity
    band_valid = data > nodata_threshold  # (bands, rows, cols)

    # Pixel is valid when enough bands are valid
    valid_band_count = band_valid.sum(axis=0)  # (rows, cols)
    mask = valid_band_count >= min_valid_bands

    total = rows * cols
    valid_pct = 100.0 * mask.sum() / max(1, total)
    print(f"  Valid mask: {mask.sum():,}/{total:,} pixels ({valid_pct:.1f}%) "
          f"(≥{min_valid_bands}/{bands} bands valid)")

    return mask


# ======================================================================
# Step 2: Downsample mask to grid
# ======================================================================

def downsample_mask(
    mask: np.ndarray,
    grid_rows: int,
    grid_cols: int,
) -> np.ndarray:
    """Downsample a binary mask to a coarse grid (fraction valid per cell)."""
    rows, cols = mask.shape
    row_edges = np.linspace(0, rows, grid_rows + 1, dtype=int)
    col_edges = np.linspace(0, cols, grid_cols + 1, dtype=int)

    grid = np.zeros((grid_rows, grid_cols), dtype=np.float64)
    for r in range(grid_rows):
        r0, r1 = row_edges[r], row_edges[r + 1]
        for c in range(grid_cols):
            c0, c1 = col_edges[c], col_edges[c + 1]
            grid[r, c] = float(mask[r0:r1, c0:c1].mean())

    print(f"  Downsampled: {rows}×{cols} → {grid_rows}×{grid_cols} grid")
    return grid


# ======================================================================
# Step 3: Connectivity → main data body
# ======================================================================

def find_main_body(
    grid: np.ndarray,
    threshold: float = 0.15,
    min_area_ratio: float = 0.01,
) -> np.ndarray:
    """Binarise grid, keep only the largest connected component."""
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
    largest = int(np.argmax(sizes)) + 1

    keep_labels = [i + 1 for i, s in enumerate(sizes) if s >= min_cells]
    kept = np.isin(labeled, keep_labels)

    if not kept.any():
        kept = labeled == largest

    # Fill holes, clean edges
    kept = ndimage.binary_fill_holes(kept)
    kept = ndimage.binary_opening(kept, se, iterations=1)

    print(f"  Components: {n_features} → {len(keep_labels)} kept "
          f"(largest={sizes[largest-1]:,} cells)")

    return kept


# ======================================================================
# Step 4: Maximum-coverage rectangle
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
    """Maximum-area rectangle with coverage ≥ min_coverage."""
    R, C = valid_mask.shape
    heights = np.zeros(C, dtype=np.int32)
    best_area = 0
    best_rect = (0, 0, 0, 0)

    for r in range(R):
        for c in range(C):
            heights[c] = heights[c] + 1 if valid_mask[r, c] else 0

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
        rows_with = np.any(valid_mask, axis=1)
        cols_with = np.any(valid_mask, axis=0)
        r_min = int(np.where(rows_with)[0][0]) if rows_with.any() else 0
        r_max = int(np.where(rows_with)[0][-1]) if rows_with.any() else R - 1
        c_min = int(np.where(cols_with)[0][0]) if cols_with.any() else 0
        c_max = int(np.where(cols_with)[0][-1]) if cols_with.any() else C - 1

    # Greedy expand
    improved = True
    while improved:
        improved = False
        for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
            nr_min, nr_max = r_min + dr, r_max + dr
            nc_min, nc_max = c_min + dc, c_max + dc
            if (0 <= nr_min <= nr_max < R and 0 <= nc_min <= nc_max < C):
                p = valid_mask[nr_min:nr_max + 1, nc_min:nc_max + 1]
                if float(p.mean()) >= min_coverage:
                    r_min, r_max, c_min, c_max = nr_min, nr_max, nc_min, nc_max
                    improved = True
                    break

    w, h = c_max - c_min + 1, r_max - r_min + 1
    cov = float(valid_mask[r_min:r_max + 1, c_min:c_max + 1].mean())
    print(f"  Rectangle: rows[{r_min},{r_max}] cols[{c_min},{c_max}] "
          f"({w}×{h} cells), coverage={cov:.1%}")
    return {"row_min": r_min, "row_max": r_max,
            "col_min": c_min, "col_max": c_max,
            "coverage": cov, "area_cells": w * h}


# ======================================================================
# Step 5: Adaptive margin
# ======================================================================

def adaptive_margin(
    grid: np.ndarray,
    grid_rect: Dict,
    pixel_gsd: float,
    grid_cell_pixels: float,
    min_margin_px: int = 2,
    max_margin_metres: float = 20.0,
) -> float:
    """Adaptive margin in grid-cell units based on edge confidence."""
    r_min, r_max = grid_rect["row_min"], grid_rect["row_max"]
    c_min, c_max = grid_rect["col_min"], grid_rect["col_max"]
    R, C = grid.shape

    edge_vals = []
    if r_min > 0:
        edge_vals.append(grid[r_min - 1, c_min:c_max + 1])
    if r_max < R - 1:
        edge_vals.append(grid[r_max + 1, c_min:c_max + 1])
    if c_min > 0:
        edge_vals.append(grid[r_min:r_max + 1, c_min - 1])
    if c_max < C - 1:
        edge_vals.append(grid[r_min:r_max + 1, c_max + 1])

    edge_conf = float(np.mean(np.concatenate([v.ravel() for v in edge_vals]))) \
        if edge_vals else 0.5

    margin_px = max(min_margin_px, int(math.ceil(1.0 / max(0.01, edge_conf))))
    margin_metres = pixel_gsd * margin_px
    margin_metres = min(max_margin_metres, max(pixel_gsd * min_margin_px, margin_metres))
    margin_cells = margin_metres / (pixel_gsd * grid_cell_pixels)

    print(f"  Margin: edge_conf={edge_conf:.3f} → {margin_px}px = "
          f"{margin_metres:.2f}m = {margin_cells:.2f} grid cells "
          f"(GSD={pixel_gsd:.4f}m/px, cell={grid_cell_pixels:.0f}px)")
    return margin_cells


# ======================================================================
# Step 6: Grid rect → pixel rect → projwin → GDAL crop
# ======================================================================

def grid_rect_to_pixel_rect(
    grid_rect: Dict,
    grid_rows: int,
    grid_cols: int,
    img_height: int,
    img_width: int,
    margin_cells: float,
) -> Tuple[int, int, int, int]:
    """Convert grid-space rectangle (+ margin) to pixel coordinates."""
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

    return r_min, r_max, c_min, c_max


def pixel_rect_to_projwin(
    pixel_rect: Tuple[int, int, int, int],
    geotransform: Tuple[float, ...],
) -> Tuple[float, float, float, float]:
    """Convert pixel rectangle to GDAL -projwin (ulx uly lrx lry)."""
    r_min, r_max, c_min, c_max = pixel_rect
    gt = geotransform
    ulx = gt[0] + c_min * gt[1]
    uly = gt[3] + r_min * gt[5]
    lrx = gt[0] + (c_max + 1) * gt[1]
    lry = gt[3] + (r_max + 1) * gt[5]
    return ulx, uly, lrx, lry


def crop_with_gdal(
    input_tiff: str,
    output_tiff: str,
    projwin: Tuple[float, float, float, float],
) -> None:
    """Crop via gdal_translate -projwin."""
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
        "-co", "TILED=YES",
        "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
        "-projwin", str(ulx), str(uly), str(lrx), str(lry),
        input_tiff,
        output_tiff,
    ]

    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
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
    print(f"  Crop: {in_mb:.1f} MB → {out_mb:.1f} MB")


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

    Parameters
    ----------
    input_tiff : str
        Path to the 4-band multispectral GeoTIFF.
    output_tiff : str or None
        Default: ``<input>_cropped.tif``.
    grid_cells : int
        Approximate grid dimension for analysis (default 200 → 200×200 grid).
    min_valid_bands : int
        Minimum bands with valid data per pixel (default 3).
    nodata_threshold : float
    confidence_threshold : float
    min_coverage : float
    min_margin_px : int
    max_margin_metres : float
    dry_run : bool

    Returns
    -------
    str — output path, or None on failure.
    """
    print("=" * 60)
    print("Smart ROI Crop — Image-based (no Metashape)")
    print("=" * 60)

    if output_tiff is None:
        base, ext = os.path.splitext(input_tiff)
        output_tiff = f"{base}_cropped{ext or '.tif'}"

    # --- 1. Read TIFF ---
    print("\n[1/6] Reading TIFF...")
    tiff = read_multiband_tiff(input_tiff)
    data = tiff["data"]
    bands, height, width = data.shape
    gsd = tiff["gsd"]

    # --- 2. Build valid mask ---
    print("\n[2/6] Building valid-data mask...")
    mask = build_valid_mask(data, min_valid_bands=min_valid_bands,
                            nodata_threshold=nodata_threshold)

    # --- 3. Downsample & find main body ---
    print("\n[3/6] Connectivity analysis...")
    grid_rows = min(grid_cells, height)
    grid_cols = min(grid_cells, width)
    # Keep aspect ratio
    aspect = width / max(1, height)
    if aspect > 1:
        grid_cols = min(grid_cells, width)
        grid_rows = max(10, int(grid_cols / aspect))
    else:
        grid_rows = min(grid_cells, height)
        grid_cols = max(10, int(grid_rows * aspect))

    grid = downsample_mask(mask, grid_rows, grid_cols)
    valid_grid = find_main_body(grid, threshold=confidence_threshold)

    # --- 4. Max rectangle ---
    print("\n[4/6] Maximum-coverage rectangle...")
    grid_rect = find_max_rect(valid_grid, min_coverage=min_coverage)

    # --- 5. Adaptive margin ---
    print("\n[5/6] Adaptive safety margin...")
    cell_pixels = height / grid_rows  # approximate
    margin_cells = adaptive_margin(grid, grid_rect, gsd, cell_pixels,
                                   min_margin_px=min_margin_px,
                                   max_margin_metres=max_margin_metres)

    # --- 6. Pixel rect → projwin → crop ---
    print("\n[6/6] Cropping...")
    pixel_rect = grid_rect_to_pixel_rect(
        grid_rect, grid_rows, grid_cols, height, width, margin_cells,
    )
    projwin = pixel_rect_to_projwin(pixel_rect, tiff["geotransform"])

    r_min, r_max, c_min, c_max = pixel_rect
    print(f"  Pixel rect: rows[{r_min},{r_max}] cols[{c_min},{c_max}] "
          f"({c_max-c_min+1}×{r_max-r_min+1} px)")
    print(f"  ProjWin: {projwin[0]:.8f} {projwin[1]:.8f} "
          f"{projwin[2]:.8f} {projwin[3]:.8f}")

    if dry_run:
        print(f"\n  [DRY RUN] Would write: {output_tiff}")
        return output_tiff

    # Ensure output dir
    out_dir = os.path.dirname(output_tiff)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    crop_with_gdal(input_tiff, output_tiff, projwin)

    # Verify
    out_ds = gdal.Open(output_tiff, gdal.GA_ReadOnly)
    out_w = out_ds.RasterXSize
    out_h = out_ds.RasterYSize
    out_b = out_ds.RasterCount
    out_ds = None
    print(f"  Output: {out_w}×{out_h} px, {out_b} bands "
          f"(was {width}×{height})")

    print(f"\n{'=' * 60}")
    print(f"Done: {output_tiff}")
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
    parser.add_argument("--output", "-o", help="Output path (default: <input>_cropped.tif)")
    parser.add_argument("--grid-cells", type=int, default=200,
                        help="Analysis grid size in cells (default: 200)")
    parser.add_argument("--min-valid-bands", type=int, default=3,
                        help="Minimum valid bands per pixel (default: 3 of 4)")
    parser.add_argument("--nodata-threshold", type=float, default=1e-6,
                        help="Values ≤ this are nodata (default: 1e-6)")
    parser.add_argument("--confidence-threshold", type=float, default=0.15,
                        help="Grid cell validity threshold (default: 0.15)")
    parser.add_argument("--min-coverage", type=float, default=0.85,
                        help="Minimum valid fraction in rect (default: 0.85)")
    parser.add_argument("--min-margin-px", type=int, default=2,
                        help="Minimum safety margin in pixels (default: 2)")
    parser.add_argument("--max-margin-metres", type=float, default=20.0,
                        help="Maximum safety margin in metres (default: 20)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Compute and report without writing")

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
