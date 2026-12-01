#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Smart Crop worker -- runs under venv Python (NOT Metashape).

Reads point-cloud coordinates from a text file, performs multi-source
density analysis, fits the maximum-coverage rectangle, computes an
adaptive crop window, and calls GDAL to produce the cropped TIFF.

Intended to be invoked by ``run_smart_crop.py`` (Metashape side) via
``subprocess.run``, but can also be used standalone::

    python run_smart_crop_worker.py points.txt ortho.tif -o cropped.tif
"""

import argparse
import math
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    from scipy import ndimage
except ImportError:
    sys.exit("scipy is required.  Install: pip install scipy")

# 原正射四周弱边保护区: 外扩留边后仍须至少内缩这么多像素, 避免把智能裁剪
# 故意丢掉的弱边再扩回来. 0 关闭.
DEFAULT_WEAK_EDGE_INSET_PX = 300


def _clamp_weak_edge_inset(r0, r1, c0, c1, height, width, inset_px):
    """Keep the crop window inset from the full orthomosaic by ``inset_px``.

    Returns ``(r0, r1, c0, c1, applied)``.  If the raster is too small for the
    requested inset on both sides, the inset is reduced so a valid window remains.
    """
    if inset_px is None or inset_px <= 0:
        return r0, r1, c0, c1, False

    max_inset_r = max(0, (height - 1) // 2 - 1)
    max_inset_c = max(0, (width - 1) // 2 - 1)
    ir = min(int(inset_px), max_inset_r)
    ic = min(int(inset_px), max_inset_c)
    if ir <= 0 and ic <= 0:
        return r0, r1, c0, c1, False

    nr0 = max(r0, ir)
    nr1 = min(r1, height - 1 - ir)
    nc0 = max(c0, ic)
    nc1 = min(c1, width - 1 - ic)
    if nr0 >= nr1 or nc0 >= nc1:
        return r0, r1, c0, c1, False
    applied = (nr0, nr1, nc0, nc1) != (r0, r1, c0, c1)
    return nr0, nr1, nc0, nc1, applied


def _pixel_window_from_projwin(projwin, gt):
    """Inverse of ``projwin = (gt0+c0*gt1, gt3+r0*gt5, gt0+(c1+1)*gt1, gt3+(r1+1)*gt5)``."""
    ulx, uly, lrx, lry = projwin
    c0 = int(round((ulx - gt[0]) / gt[1]))
    r0 = int(round((uly - gt[3]) / gt[5]))
    c1 = int(round((lrx - gt[0]) / gt[1])) - 1
    r1 = int(round((lry - gt[3]) / gt[5])) - 1
    return r0, r1, c0, c1


def _projwin_from_pixel_window(r0, r1, c0, c1, gt):
    return (
        gt[0] + c0 * gt[1],
        gt[3] + r0 * gt[5],
        gt[0] + (c1 + 1) * gt[1],
        gt[3] + (r1 + 1) * gt[5],
    )


# --- project root on sys.path -------------------------------------------------
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# --- GDAL environment (before osgeo.gdal) -------------------------------------
from aqmi_ms.utils.gdal import build_gdal_runtime_env
_gdal_env = build_gdal_runtime_env()
for _key, _val in _gdal_env.items():
    if _key == "PATH":
        os.environ["PATH"] = _val
    elif _key in ("GDAL_DATA", "PROJ_LIB"):
        os.environ[_key] = _val
os.environ.setdefault("GDAL_SKIP", "FITS")
os.environ.setdefault("CPL_LOG_ERRORS", "OFF")

from osgeo import gdal
gdal.PushErrorHandler("CPLQuietErrorHandler")


# ======================================================================
# Coordinate helpers
# ======================================================================

def _deg_to_metres(dx, dy, ref_lat):
    lat_rad = math.radians(ref_lat)
    return dx * 111320.0 * math.cos(lat_rad), dy * 111320.0


def _metres_to_deg(dx, dy, ref_lat):
    lat_rad = math.radians(ref_lat)
    cos_lat = max(0.001, math.cos(lat_rad))
    return dx / (111320.0 * cos_lat), dy / 111320.0


# ======================================================================
# I/O: read points from text file
# ======================================================================

def load_points(path: str, max_points: int = 500_000) -> Tuple[np.ndarray, bool, int]:
    """Load (x, y[, z]) points from a text file.  Parses CRS header.

    File format:
        # epsg=4326 geographic=True
        x1 y1 z1
        x2 y2 z2
        ...

    Returns (points_xy, is_geographic, epsg_code).
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    raw = np.loadtxt(path, dtype=np.float64, ndmin=2, max_rows=max_points,
                     comments="#")
    if raw.shape[1] < 2:
        raise ValueError(f"Points file must have at least 2 columns; got {raw.shape[1]}")
    pts = raw[:, :2]

    # Parse header for CRS info
    is_geo = False
    epsg = None
    with open(path, "r", encoding="ascii") as f:
        first = f.readline()
        if first.startswith("#"):
            import re
            m_geo = re.search(r"geographic=(\w+)", first)
            if m_geo:
                is_geo = m_geo.group(1).lower() == "true"
            m_epsg = re.search(r"epsg=(\d+)", first)
            if m_epsg:
                epsg = int(m_epsg.group(1))

    print(f"  Loaded {pts.shape[0]:,} points  "
          f"(EPSG={epsg}, geographic={is_geo})")
    return pts, is_geo, epsg


def filter_outliers(points_xy: np.ndarray, percentile: float = 0.5) -> np.ndarray:
    """Remove extreme spatial outliers using percentile-based clipping.

    Points outside [percentile, 100-percentile] in either X or Y are
    discarded.  Default 0.5% trims ~1% of points (top + bottom tails).
    """
    n_before = len(points_xy)
    x, y = points_xy[:, 0], points_xy[:, 1]

    x_lo, x_hi = np.percentile(x, [percentile, 100.0 - percentile])
    y_lo, y_hi = np.percentile(y, [percentile, 100.0 - percentile])

    # Also filter by robust range: exclude points > 5x IQR from median
    x_iqr = np.percentile(x, 75) - np.percentile(x, 25)
    y_iqr = np.percentile(y, 75) - np.percentile(y, 25)
    x_med, y_med = np.median(x), np.median(y)
    x_rng_lo = x_med - 8.0 * x_iqr
    x_rng_hi = x_med + 8.0 * x_iqr
    y_rng_lo = y_med - 8.0 * y_iqr
    y_rng_hi = y_med + 8.0 * y_iqr

    mask = (
        (x >= max(x_lo, x_rng_lo)) & (x <= min(x_hi, x_rng_hi)) &
        (y >= max(y_lo, y_rng_lo)) & (y <= min(y_hi, y_rng_hi))
    )
    filtered = points_xy[mask]
    n_removed = n_before - len(filtered)
    if n_removed > 0:
        print(f"  Filtered {n_removed} outliers "
              f"(X:[{x_lo:.1f},{x_hi:.1f}] Y:[{y_lo:.1f},{y_hi:.1f}])")
    return filtered


# ======================================================================
# Density grid
# ======================================================================

def make_grid(points_xy: np.ndarray, cell_size: float = 2.0,
              pad: float = 20.0) -> Dict:
    """Create a common grid covering all points (metric coords)."""
    x, y = points_xy[:, 0], points_xy[:, 1]
    xmin = float(np.min(x)) - pad
    xmax = float(np.max(x)) + pad
    ymin = float(np.min(y)) - pad
    ymax = float(np.max(y)) + pad

    x_range = max(cell_size, xmax - xmin)
    y_range = max(cell_size, ymax - ymin)
    cols = max(2, int(math.ceil(x_range / cell_size)))
    rows = max(2, int(math.ceil(y_range / cell_size)))

    xmax = xmin + cols * cell_size
    ymax = ymin + rows * cell_size

    x_edges = np.linspace(xmin, xmax, cols + 1, dtype=np.float64)
    y_edges = np.linspace(ymin, ymax, rows + 1, dtype=np.float64)

    print(f"  Grid: {rows}x{cols} cells @ {cell_size:.1f}m")
    return {"x_edges": x_edges, "y_edges": y_edges,
            "rows": rows, "cols": cols, "cell_size": cell_size,
            "extent": (xmin, xmax, ymin, ymax)}


def build_pc_density(points_xy, x_edges, y_edges, sigma=1.0):
    """2-D histogram of point counts per cell, Gaussian-smoothed."""
    grid, _, _ = np.histogram2d(points_xy[:, 0], points_xy[:, 1],
                                bins=[x_edges, y_edges])
    grid = grid.T
    if sigma > 0:
        grid = ndimage.gaussian_filter(grid.astype(np.float64), sigma=sigma)
    print(f"  PC density: max={grid.max():.1f}, "
          f"mean={grid[grid>0].mean():.1f} pts/cell")
    return grid


# ======================================================================
# Fusion
# ======================================================================

def normalise(arr):
    vmin, vmax = arr.min(), arr.max()
    if vmax - vmin < 1e-12:
        return np.zeros_like(arr, dtype=np.float64)
    return (arr - vmin) / (vmax - vmin)


def fuse(pc_density, cam_coverage=None, nodata_mask=None,
         weights=None):
    if weights is None:
        weights = {"pc": 0.4, "cam": 0.3, "nodata": 0.3}
    shape = pc_density.shape
    conf = np.zeros(shape, dtype=np.float64)
    w_sum = 0.0

    w = weights.get("pc", 0.0)
    if w > 0:
        conf += w * normalise(pc_density.astype(np.float64))
        w_sum += w

    w = weights.get("cam", 0.0)
    if w > 0 and cam_coverage is not None:
        conf += w * normalise(cam_coverage.astype(np.float64))
        w_sum += w

    w = weights.get("nodata", 0.0)
    if w > 0 and nodata_mask is not None:
        conf += w * nodata_mask.astype(np.float64)
        w_sum += w

    return np.clip(conf / max(0.001, w_sum), 0.0, 1.0)


# ======================================================================
# Connectivity -> largest component
# ======================================================================

def largest_component(grid, threshold=0.15, min_area_ratio=0.01):
    total = grid.size
    raw = grid >= threshold
    pct = 100.0 * raw.sum() / max(1, total)
    print(f"  Threshold >={threshold}: {raw.sum()}/{total} ({pct:.1f}%)")

    if not raw.any():
        return np.ones(grid.shape, dtype=bool)

    se = np.ones((3, 3), dtype=bool)
    mask = ndimage.binary_closing(raw, se, iterations=1)
    mask = ndimage.binary_opening(mask, se, iterations=1)

    labeled, nf = ndimage.label(mask)
    if nf == 0:
        return mask

    sizes = ndimage.sum(np.ones_like(mask, dtype=int), labeled,
                        index=range(1, nf + 1))
    min_cells = max(1, int(total * min_area_ratio))

    keep = [i + 1 for i, s in enumerate(sizes) if s >= min_cells]
    kept = np.isin(labeled, keep)
    if not kept.any():
        kept = labeled == (int(np.argmax(sizes)) + 1)

    kept = ndimage.binary_fill_holes(kept)
    kept = ndimage.binary_opening(kept, se, iterations=1)
    print(f"  Components: {nf} -> {len(keep)} kept")
    return kept


def mask_rect_ratio(mask):
    """Filled mask cells / bounding-box cells of the footprint mask
    (1.0 = perfect axis-aligned rectangle)."""
    r_idx = np.where(mask.any(axis=1))[0]
    c_idx = np.where(mask.any(axis=0))[0]
    if r_idx.size == 0 or c_idx.size == 0:
        return 0.0
    bbox_cells = (r_idx[-1] - r_idx[0] + 1) * (c_idx[-1] - c_idx[0] + 1)
    return float(mask.sum()) / float(bbox_cells)


# ======================================================================
# Center-growing rectangle (replaces binary mask + max-rect)
# ======================================================================

def grow_rect_from_center(
    confidence: np.ndarray,
    stop_threshold: float = 0.05,
    stop_threshold_top: Optional[float] = None,
    stop_threshold_bottom: Optional[float] = None,
    stop_threshold_left: Optional[float] = None,
    stop_threshold_right: Optional[float] = None,
    max_shrink_ratio: float = 0.80,
    max_shrink_ratio_row: Optional[float] = None,
    max_shrink_ratio_col: Optional[float] = None,
) -> Dict:
    """Grow a rectangle outward from the density centre-of-mass.

    Starts with a small seed at the weighted centre of *confidence*,
    then expands each edge one cell at a time.  An expansion is
    accepted when the **mean confidence of the new row/column** is
    >= the per-edge *stop_threshold* (falling back to the global
    *stop_threshold* when a per-edge value is ``None``).

    Higher per-edge stop_threshold → stops earlier on that edge → more
    cropping on that side.  Lower → keeps growing → less cropping.

    The rectangle is constrained to at least *max_shrink_ratio* of the
    full grid extent in each dimension, preventing over-cropping when
    the point cloud is uniformly dense.

    When *max_shrink_ratio_row* / *max_shrink_ratio_col* are provided they
    override *max_shrink_ratio* for the row (vertical) / column (horizontal)
    axis respectively, allowing asymmetric crop control.

    Returns
    -------
    dict with keys ``r0, r1, c0, c1, coverage`` (all in grid-cell units).
    """
    R, C = confidence.shape

    # Resolve per-edge thresholds
    st_top = stop_threshold if stop_threshold_top is None else stop_threshold_top
    st_bot = stop_threshold if stop_threshold_bottom is None else stop_threshold_bottom
    st_lef = stop_threshold if stop_threshold_left is None else stop_threshold_left
    st_rig = stop_threshold if stop_threshold_right is None else stop_threshold_right

    # Resolve per-axis ratios (fall back to unified ratio)
    ratio_row = max_shrink_ratio if max_shrink_ratio_row is None else max_shrink_ratio_row
    ratio_col = max_shrink_ratio if max_shrink_ratio_col is None else max_shrink_ratio_col

    # ---- seed: weighted centre of mass ----
    total = confidence.sum()
    if total < 1e-12:
        # uniform fallback: centre of grid
        r_ctr, c_ctr = R // 2, C // 2
    else:
        rr = np.arange(R, dtype=np.float64).reshape(-1, 1)
        cc = np.arange(C, dtype=np.float64).reshape(1, -1)
        r_ctr = int(round(float((confidence * rr).sum()) / total))
        c_ctr = int(round(float((confidence * cc).sum()) / total))
        r_ctr = max(0, min(R - 1, r_ctr))
        c_ctr = max(0, min(C - 1, c_ctr))

    # ---- seed rectangle (3x3 or smaller at edges) ----
    r0 = max(0, r_ctr - 1)
    r1 = min(R - 1, r_ctr + 1)
    c0 = max(0, c_ctr - 1)
    c1 = min(C - 1, c_ctr + 1)

    # ---- minimum allowed extent (prevent over-cropping) ----
    min_h = max(3, int(R * ratio_row))
    min_w = max(3, int(C * ratio_col))

    # ---- grow outward ----
    def _row_mean(r):
        return float(confidence[r, c0:c1 + 1].mean())

    def _col_mean(c):
        return float(confidence[r0:r1 + 1, c].mean())

    changed = True
    while changed:
        changed = False
        # Expand top
        if r0 > 0 and _row_mean(r0 - 1) >= st_top:
            r0 -= 1; changed = True
        # Expand bottom
        if r1 < R - 1 and _row_mean(r1 + 1) >= st_bot:
            r1 += 1; changed = True
        # Expand left
        if c0 > 0 and _col_mean(c0 - 1) >= st_lef:
            c0 -= 1; changed = True
        # Expand right
        if c1 < C - 1 and _col_mean(c1 + 1) >= st_rig:
            c1 += 1; changed = True

    # ---- enforce minimum extent (per-axis) ----
    while (r1 - r0 + 1) < min_h:
        if r0 > 0:
            r0 -= 1
        if r1 < R - 1:
            r1 += 1
        if r0 == 0 and r1 == R - 1:
            break
    while (c1 - c0 + 1) < min_w:
        if c0 > 0:
            c0 -= 1
        if c1 < C - 1:
            c1 += 1
        if c0 == 0 and c1 == C - 1:
            break

    w, h = c1 - c0 + 1, r1 - r0 + 1
    cov = float(confidence[r0:r1 + 1, c0:c1 + 1].mean())
    grid_mean = float(confidence.mean())
    print(f"  Seed @ ({r_ctr},{c_ctr}) -> rect [{r0},{r1}]x[{c0},{c1}] "
          f"({w}x{h} cells)  mean_conf={cov:.3f}  (grid_mean={grid_mean:.3f})"
          f"  ratio_row={ratio_row:.2f} ratio_col={ratio_col:.2f}")
    return {"r0": r0, "r1": r1, "c0": c0, "c1": c1, "coverage": cov}


# ======================================================================
# Adaptive margin
# ======================================================================

def adaptive_margin(grid, rect, cell_size_m, gsd_m_per_px,
                    min_px=2, max_m=20.0):
    """Adaptive margin in grid-cell units.

    Parameters
    ----------
    cell_size_m : float  -- grid cell side length in **metres**.
    gsd_m_per_px : float -- orthomosaic GSD in **metres per pixel**.
    """
    r0, r1, c0, c1 = rect["r0"], rect["r1"], rect["c0"], rect["c1"]
    R, C = grid.shape
    parts = []
    if r0 > 0:     parts.append(grid[r0-1, c0:c1+1].ravel())
    if r1 < R-1:   parts.append(grid[r1+1, c0:c1+1].ravel())
    if c0 > 0:     parts.append(grid[r0:r1+1, c0-1].ravel())
    if c1 < C-1:   parts.append(grid[r0:r1+1, c1+1].ravel())

    ec = float(np.mean(np.concatenate(parts))) if parts else 0.5
    m_px = max(min_px, int(math.ceil(1.0 / max(0.01, ec))))
    m_m = gsd_m_per_px * m_px
    m_m = min(max_m, m_m)
    m_cells = m_m / cell_size_m
    print(f"  Margin: ec={ec:.3f} -> {m_px} px = {m_m:.2f} m = {m_cells:.1f} cells"
          f"  (GSD={gsd_m_per_px:.4f} m/px, cell={cell_size_m:.1f} m)")
    return m_cells


# ======================================================================
# Projwin
# ======================================================================


# ======================================================================
# GDAL crop
# ======================================================================

def gdal_crop(in_tiff, out_tiff, projwin):
    import subprocess
    from aqmi_ms.utils.gdal import (
        build_gdal_runtime_env, find_gdal_translate_executable,
        _validate_output_file,
    )
    exe = find_gdal_translate_executable()
    if exe is None:
        raise RuntimeError("gdal_translate not found")
    ulx, uly, lrx, lry = projwin
    cmd = [exe, "-of", "GTiff", "-co", "TILED=YES", "-co", "COMPRESS=LZW",
           "-co", "BIGTIFF=IF_SAFER",
           "-projwin", str(ulx), str(uly), str(lrx), str(lry),
           in_tiff, out_tiff]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       stdin=subprocess.DEVNULL, env=build_gdal_runtime_env())
    if r.returncode != 0:
        raise RuntimeError(f"gdal_translate: {r.stderr.decode('utf-8', errors='replace')}")
    _validate_output_file(out_tiff)
    in_mb = os.path.getsize(in_tiff) / 1e6
    out_mb = os.path.getsize(out_tiff) / 1e6
    print(f"  Crop: {in_mb:.1f} MB -> {out_mb:.1f} MB")


def _read_edge_valid_mask(input_tiff: str, block_rows: int = 512) -> np.ndarray:
    """Build a per-pixel valid mask from all raster bands.

    The multispectral exporter writes white background as approximately 2.0
    after DN/32768 normalization while the declared NoData value is 0.  Both
    representations are treated as invalid.  A pixel is valid only when all
    bands are valid.
    """
    ds = gdal.Open(input_tiff, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Unable to open raster: {input_tiff}")

    try:
        width, height = ds.RasterXSize, ds.RasterYSize
        valid = np.ones((height, width), dtype=bool)
        nodata_values = [
            ds.GetRasterBand(index).GetNoDataValue()
            for index in range(1, ds.RasterCount + 1)
        ]

        for y0 in range(0, height, block_rows):
            rows = min(block_rows, height - y0)
            block_valid = np.ones((rows, width), dtype=bool)

            for band_index in range(1, ds.RasterCount + 1):
                band = ds.GetRasterBand(band_index)
                values = band.ReadAsArray(0, y0, width, rows)
                if values is None:
                    raise RuntimeError(
                        f"Unable to read raster band {band_index}: {input_tiff}"
                    )

                band_valid = np.isfinite(values)
                nodata = nodata_values[band_index - 1]
                if nodata is not None:
                    band_valid &= values != nodata

                # Normalized multispectral white background is 65535/32768.
                # It is not reliably represented by the TIFF NoData mask.
                if np.issubdtype(values.dtype, np.floating):
                    band_valid &= values < 1.5
                else:
                    band_valid &= values < 65535

                block_valid &= band_valid

            valid[y0:y0 + rows] = block_valid

        return valid
    finally:
        ds = None


def edge_nodata_crop_window(
    input_tiff: str,
    initial_window: Optional[Tuple[int, int, int, int]] = None,
    connectivity: int = 1,
) -> Optional[Tuple[int, int, int, int]]:
    """Return an edge-only NoData crop window as (x0, y0, x1, y1).

    NoData in the center is intentionally ignored.  Only invalid pixels
    connected to the outer image boundary are removed.  The returned window
    is the bounding rectangle of all remaining pixels, so all four edges are
    straight and rectangular.
    """
    valid = _read_edge_valid_mask(input_tiff)
    height, width = valid.shape

    if initial_window is None:
        initial_window = (0, 0, width, height)

    initial_x0, initial_y0, initial_x1, initial_y1 = initial_window
    initial_x0 = max(0, min(width - 1, int(initial_x0)))
    initial_y0 = max(0, min(height - 1, int(initial_y0)))
    initial_x1 = max(initial_x0 + 1, min(width, int(initial_x1)))
    initial_y1 = max(initial_y0 + 1, min(height, int(initial_y1)))

    # The density stage supplies the candidate rectangle.  Treat its four
    # sides as the new outer boundary, so only NoData on the candidate edges
    # can be removed.  NoData in the candidate center remains untouched.
    valid = valid[initial_y0:initial_y1, initial_x0:initial_x1]
    height, width = valid.shape
    invalid = ~valid

    if not invalid.any():
        print("  Edge NoData: no invalid pixels found, keep full raster")
        return (0, 0, width, height)

    structure = ndimage.generate_binary_structure(2, connectivity)
    edge_seed = np.zeros_like(invalid, dtype=bool)
    edge_seed[0, :] = invalid[0, :]
    edge_seed[-1, :] = invalid[-1, :]
    edge_seed[:, 0] |= invalid[:, 0]
    edge_seed[:, -1] |= invalid[:, -1]

    # Propagate only through invalid pixels connected to the outer boundary.
    edge_invalid = ndimage.binary_propagation(
        edge_seed,
        structure=structure,
        mask=invalid,
    )
    # Trim complete outer rows/columns while any edge-connected NoData
    # remains on the current rectangle boundary.  This intentionally removes
    # a whole row/column, producing straight edges instead of a jagged mask.
    x0, y0, x1, y1 = 0, 0, width, height
    changed = True
    while changed and x0 < x1 and y0 < y1:
        changed = False
        if edge_invalid[y0, x0:x1].any():
            y0 += 1
            changed = True
        if y0 < y1 and edge_invalid[y1 - 1, x0:x1].any():
            y1 -= 1
            changed = True
        if x0 < x1 and edge_invalid[y0:y1, x0].any():
            x0 += 1
            changed = True
        if x0 < x1 and edge_invalid[y0:y1, x1 - 1].any():
            x1 -= 1
            changed = True

    if x0 >= x1 or y0 >= y1:
        raise RuntimeError(
            f"Raster contains no valid rectangular interior after edge NoData removal: {input_tiff}"
        )

    absolute_x0 = initial_x0 + x0
    absolute_y0 = initial_y0 + y0
    absolute_x1 = initial_x0 + x1
    absolute_y1 = initial_y0 + y1

    print(
        f"  Edge NoData crop: x[{absolute_x0},{absolute_x1}) "
        f"y[{absolute_y0},{absolute_y1}) "
        f"removed top={y0}px bottom={height-y1}px "
        f"left={x0}px right={width-x1}px"
    )
    print(
        "  Center NoData is ignored; output boundary is a smooth "
        "axis-aligned rectangle"
    )
    return (absolute_x0, absolute_y0, absolute_x1, absolute_y1)


# ======================================================================
# Main
# ======================================================================

def run_worker(
    points_path: str,
    input_tiff: str,
    output_tiff: Optional[str] = None,
    cameras_path: Optional[str] = None,
    cell_size: float = 2.0,
    confidence_threshold: float = 0.05,
    confidence_threshold_top: Optional[float] = None,
    confidence_threshold_bottom: Optional[float] = None,
    confidence_threshold_left: Optional[float] = None,
    confidence_threshold_right: Optional[float] = None,
    max_shrink_ratio: float = 0.80,
    max_shrink_ratio_row: Optional[float] = None,
    max_shrink_ratio_col: Optional[float] = None,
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
    weak_edge_inset_px: int = DEFAULT_WEAK_EDGE_INSET_PX,
    crop_mode: str = "auto",
    mask_threshold: float = 0.15,
    rect_threshold: float = 0.95,
    dry_run: bool = False,
) -> Optional[str]:
    """Main entry point for the worker process.

    crop_extra_* : float
        Additional hard crop in **metres** applied to each edge AFTER the
        density-based rectangle and adaptive margin have been computed.
        Positive values shrink the window inward from that edge;
        negative values expand the window outward from that edge.
        Set to 0.0 (default) for no extra crop on that edge.
        NOTE: Requires correct CRS unit detection (metres vs degrees).

    crop_extra_*_px : int
        Additional hard crop in **pixels** applied directly to the pixel
        rectangle.  CRS-agnostic — always works regardless of projection.
        Positive = shrink inward (fewer pixels), negative = expand outward.
        Applied BEFORE the metre-based crop_extra_*.

    weak_edge_inset_px : int
        Final guard against expanding soft orthomosaic fringes back in.
        After all expand/shrink extras, the window is clamped so it stays at
        least this many pixels inside the full raster on every side
        (default 300).  Pass 0 to disable.

    Returns output path on success, or None.
    """
    print("=" * 60)
    print("Smart Crop Worker -- point-cloud density analysis")
    print("=" * 60)
    t0 = time.time()

    if output_tiff is None:
        base, ext = os.path.splitext(input_tiff)
        output_tiff = f"{base}_cropped{ext or '.tif'}"

    # ---- 1. Load points ----
    print("\n[1/6] Loading point cloud ...")
    pts, is_geo, epsg = load_points(points_path)
    if pts is None or len(pts) < 3:
        print("  ERROR: insufficient points")
        return None

    # ---- 1b. Filter outliers ----
    pts = filter_outliers(pts)
    if len(pts) < 3:
        print("  ERROR: too few points after outlier filtering")
        return None

    # ---- 1c. Coordinate-based CRS cross-check ----
    # Distinguish local-metric coords (small values, e.g. < 50) from
    # geographic degrees (large absolute values, e.g. lon ~111, lat ~30).
    x_abs = float(np.max(np.abs(pts[:, 0])))
    y_abs = float(np.max(np.abs(pts[:, 1])))
    looks_geo = (x_abs > 50 and x_abs < 360) and (y_abs > 3 and y_abs < 90)

    if looks_geo and not is_geo:
        print(f"  Coords look geographic (|x|max={x_abs:.2f} |y|max={y_abs:.2f}),"
              f" overriding is_geo=True")
        is_geo = True
    elif not looks_geo and is_geo:
        print(f"  is_geo=True but coords look local-metric"
              f" (|x|max={x_abs:.1f} |y|max={y_abs:.1f}),"
              f" forcing is_geo=False")
        is_geo = False

    # Determine if geographic and convert to metric
    ref_lat = float(np.mean(pts[:, 1]))
    if is_geo:
        center_lon = float(np.mean(pts[:, 0]))
        center_lat = float(np.mean(pts[:, 1]))
        dx_m, dy_m = _deg_to_metres(pts[:, 0] - center_lon,
                                    pts[:, 1] - center_lat, ref_lat)
        pts_m = np.column_stack([dx_m, dy_m])
        print(f"  Geographic -> metric (centre {center_lon:.6f}, {center_lat:.6f})")
    else:
        center_lon, center_lat = 0.0, 0.0
        pts_m = pts.copy()
        print("  Already metric")

    # ---- 2. Build density grid ----
    print("\n[2/6] Building density grid ...")
    grid_info = make_grid(pts_m, cell_size=cell_size)
    density = build_pc_density(pts_m, grid_info["x_edges"],
                               grid_info["y_edges"])

    # ---- 3. Confidence map ----
    print("\n[3/6] Building confidence map ...")
    confidence = fuse(density, cam_coverage=None, nodata_mask=None)

    # ---- 4. Footprint check: crop only axis-aligned rectangles ----
    print("\n[4/6] Footprint check ...")
    if crop_mode == "rect":
        print("  Mode rect requested: applying axis-aligned crop directly")
    else:
        mask = largest_component(confidence, threshold=mask_threshold)
        ratio = mask_rect_ratio(mask)
        print(f"  Footprint rect_ratio={ratio:.3f}  "
              f"(auto->rect threshold {rect_threshold:.2f})")
        if ratio < rect_threshold:
            print("  -> Footprint is NOT an axis-aligned rectangle")
            print("  -> 跳过裁剪（非轴对齐矩形测区，矩形窗口会裁掉有效数据）")
            print("     input is returned unchanged")
            print("SMART_CROP_STATUS=skipped")
            return input_tiff
        print("  -> Footprint is an axis-aligned rectangle: applying rect crop")

    # ---- 4b. Grow rectangle from centre (axis-aligned rect path) ----
    print("\n[4b/6] Growing rectangle from centre ...")
    rect = grow_rect_from_center(
        confidence,
        stop_threshold=confidence_threshold,
        stop_threshold_top=confidence_threshold_top,
        stop_threshold_bottom=confidence_threshold_bottom,
        stop_threshold_left=confidence_threshold_left,
        stop_threshold_right=confidence_threshold_right,
        max_shrink_ratio=max_shrink_ratio,
        max_shrink_ratio_row=max_shrink_ratio_row,
        max_shrink_ratio_col=max_shrink_ratio_col,
    )

    # ---- 5. Margin + projwin ----
    print("\n[5/6] Adaptive margin + crop window ...")

    # Read TIFF geotransform -- need it for both GSD and projwin
    ds = gdal.Open(input_tiff, gdal.GA_ReadOnly)
    gt = ds.GetGeoTransform()
    w, h = ds.RasterXSize, ds.RasterYSize
    raster_wkt = ds.GetProjection()
    ds = None

    # 栅格自身的 CRS 决定单位换算 —— 不能复用点云的 is_geo:
    # 无人机 GPS 点云恒为经纬度, 而导出的正射可能是投影坐标系(米,
    # 如 --epsg CGCS2000)。混用时 GSD 与米制偏移会被错误地乘/除 111320
    # (实测: CGCS2000 栅格 0.0405 m/px 被打印成 GSD=4509 m/px)。
    raster_is_geo = False
    if raster_wkt:
        from osgeo import osr as _osr
        _srs = _osr.SpatialReference()
        if _srs.ImportFromWkt(raster_wkt) == 0:
            raster_is_geo = _srs.IsGeographic() == 1 and _srs.IsProjected() != 1
    else:
        print("  WARNING: raster has no CRS; assuming projected (metres)")

    # Compute GSD in METRES per pixel
    gsd_crs = (abs(gt[1]) + abs(gt[5])) / 2.0  # CRS units per pixel
    if raster_is_geo:
        # 度/像素 -> 米/像素: x 方向按栅格顶边纬度取 cos(与 _deg_to_metres 同口径)
        lat_top = gt[3]
        gsd_m = (abs(gt[1]) * math.cos(math.radians(lat_top))
                 + abs(gt[5])) / 2.0 * 111320.0
    else:
        gsd_m = gsd_crs  # already metres
    print(f"  Raster CRS: {'geographic(deg)' if raster_is_geo else 'projected/assumed metres'}"
          f" -> GSD={gsd_m:.4f} m/px")

    cell_size_m = grid_info["cell_size"]  # grid cell in metres
    margin = adaptive_margin(confidence, rect, cell_size_m, gsd_m,
                             min_px=min_margin_px, max_m=max_margin_m)

    # Compute pixel rect from grid rect + margin (unified for geo & non-geo)
    re = np.linspace(0, h, grid_info["rows"] + 1)
    ce = np.linspace(0, w, grid_info["cols"] + 1)

    r0 = int(re[max(0, int(rect["r0"] - margin))])
    r1 = int(re[min(grid_info["rows"], int(rect["r1"] + 1 + margin))])
    c0 = int(ce[max(0, int(rect["c0"] - margin))])
    c1 = int(ce[min(grid_info["cols"], int(rect["c1"] + 1 + margin))])

    r0, r1 = max(0, r0), min(h - 1, r1)
    c0, c1 = max(0, c0), min(w - 1, c1)

    # ---- 5b. Edge NoData cleanup inside density candidate ----
    # Point-cloud density determines the candidate rectangle first.  The
    # raster edge pass then removes complete candidate-boundary rows/columns
    # containing edge-connected NoData, while ignoring isolated center NoData.
    print("\n[5b/6] Edge NoData cleanup inside density rectangle ...")
    density_window = (c0, r0, c1 + 1, r1 + 1)
    edge_window = edge_nodata_crop_window(
        input_tiff,
        initial_window=density_window,
    )
    c0, r0, c1_exclusive, r1_exclusive = edge_window
    c1 = c1_exclusive - 1
    r1 = r1_exclusive - 1

    # ---- 5c. Pixel-based hard crop (CRS-agnostic, always works) ----
    px_crop = {
        "top": crop_extra_top_px, "bottom": crop_extra_bottom_px,
        "left": crop_extra_left_px, "right": crop_extra_right_px,
    }
    if any(v != 0 for v in px_crop.values()):
        r0_old, r1_old, c0_old, c1_old = r0, r1, c0, c1
        r0 += px_crop["top"]       # + shrink from top (r0 increases)
        r1 -= px_crop["bottom"]    # + shrink from bottom (r1 decreases)
        c0 += px_crop["left"]      # + shrink from left (c0 increases)
        c1 -= px_crop["right"]     # + shrink from right (c1 decreases)
        # Clamp to image bounds
        r0 = max(0, min(h - 1, r0))
        r1 = max(0, min(h - 1, r1))
        c0 = max(0, min(w - 1, c0))
        c1 = max(0, min(w - 1, c1))
        if r0 < r1 and c0 < c1:
            print(f"  Pixel crop: rows[{r0_old},{r1_old}]->[{r0},{r1}] "
                  f"cols[{c0_old},{c1_old}]->[{c0},{c1}] "
                  f"(top={px_crop['top']:+d} bot={px_crop['bottom']:+d} "
                  f"left={px_crop['left']:+d} right={px_crop['right']:+d} px)")
        else:
            print(f"  WARNING: pixel crop would flip window, skipped "
                  f"(r0={r0} r1={r1} c0={c0} c1={c1})")
            r0, r1, c0, c1 = r0_old, r1_old, c0_old, c1_old

    # Convert pixel rect -> projwin
    projwin = _projwin_from_pixel_window(r0, r1, c0, c1, gt)

    print(f"  ProjWin: {projwin[0]:.8f} {projwin[1]:.8f} "
          f"{projwin[2]:.8f} {projwin[3]:.8f}")

    # ---- 5d. Hard crop offsets (metres -> CRS units) ----
    extra = {
        "top": crop_extra_top, "bottom": crop_extra_bottom,
        "left": crop_extra_left, "right": crop_extra_right,
    }
    if any(v != 0 for v in extra.values()):
        if raster_is_geo:
            # Convert metres to degrees at reference latitude
            # (仅地理坐标系栅格需要; 投影坐标系(米)直接加)
            deg_per_m_x, deg_per_m_y = _metres_to_deg(1.0, 1.0, ref_lat)
            top_m = crop_extra_top * abs(deg_per_m_y)
            bot_m = crop_extra_bottom * abs(deg_per_m_y)
            lef_m = crop_extra_left * abs(deg_per_m_x)
            rig_m = crop_extra_right * abs(deg_per_m_x)
        else:
            top_m, bot_m, lef_m, rig_m = \
                crop_extra_top, crop_extra_bottom, crop_extra_left, crop_extra_right

        ulx, uly, lrx, lry = projwin
        ulx += lef_m    # shrink from left
        lrx -= rig_m    # shrink from right
        uly -= top_m    # shrink from top
        lry += bot_m    # shrink from bottom

        # Clamp — don't let window flip inside-out
        if ulx < lrx and lry < uly:
            projwin = (ulx, uly, lrx, lry)
            r0, r1, c0, c1 = _pixel_window_from_projwin(projwin, gt)
            r0 = max(0, min(h - 1, r0))
            r1 = max(0, min(h - 1, r1))
            c0 = max(0, min(w - 1, c0))
            c1 = max(0, min(w - 1, c1))
            projwin = _projwin_from_pixel_window(r0, r1, c0, c1, gt)
            print(f"  After hard crop: {projwin[0]:.8f} {projwin[1]:.8f} "
                  f"{projwin[2]:.8f} {projwin[3]:.8f} "
                  f"(top={top_m:.2f} bot={bot_m:.2f} left={lef_m:.2f} right={rig_m:.2f})")
        else:
            print(f"  WARNING: hard crop would flip window, skipped "
                  f"(ulx={ulx:.2f} lrx={lrx:.2f} lry={lry:.2f} uly={uly:.2f})")

    # ---- 5e. Weak-edge inset: never expand soft fringes back in ----
    r0_old, r1_old, c0_old, c1_old = r0, r1, c0, c1
    r0, r1, c0, c1, weak_applied = _clamp_weak_edge_inset(
        r0, r1, c0, c1, h, w, weak_edge_inset_px,
    )
    if weak_applied:
        projwin = _projwin_from_pixel_window(r0, r1, c0, c1, gt)
        print(
            f"  Weak-edge inset {weak_edge_inset_px}px: "
            f"rows[{r0_old},{r1_old}]->[{r0},{r1}] "
            f"cols[{c0_old},{c1_old}]->[{c0},{c1}]"
        )
    elif weak_edge_inset_px and weak_edge_inset_px > 0:
        print(f"  Weak-edge inset {weak_edge_inset_px}px: already satisfied / no change")

    if dry_run:
        print(f"\n  [DRY RUN] elapsed {time.time()-t0:.1f}s -> {output_tiff}")
        print("SMART_CROP_STATUS=cropped")
        return output_tiff

    # ---- 6. GDAL crop ----
    print("\n[6/6] GDAL crop ...")
    out_dir = os.path.dirname(output_tiff)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    gdal_crop(input_tiff, output_tiff, projwin)

    print(f"\n{'=' * 60}")
    print(f"Done: {output_tiff}  ({time.time()-t0:.1f}s)")
    print(f"{'=' * 60}")
    print("SMART_CROP_STATUS=cropped")
    return output_tiff


# ======================================================================
# CLI
# ======================================================================

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Smart Crop Worker")
    ap.add_argument("points", help="Point cloud text file (X Y [Z] per line)")
    ap.add_argument("tiff", help="Input multispectral TIFF")
    ap.add_argument("--output", "-o", help="Output cropped TIFF")
    ap.add_argument("--cameras", help="Camera positions file (optional)")
    ap.add_argument("--cell-size", type=float, default=2.0)
    ap.add_argument("--confidence-threshold", "--stop-threshold",
                    type=float, default=0.05,
                    help="Stop growing when new row/col mean < this (default: 0.05)")
    ap.add_argument("--stop-threshold-top", type=float, default=None,
                    help="Override stop-threshold for top edge (上)")
    ap.add_argument("--stop-threshold-bottom", type=float, default=None,
                    help="Override stop-threshold for bottom edge (下)")
    ap.add_argument("--stop-threshold-left", type=float, default=None,
                    help="Override stop-threshold for left edge (左)")
    ap.add_argument("--stop-threshold-right", type=float, default=None,
                    help="Override stop-threshold for right edge (右)")
    ap.add_argument("--max-shrink-ratio", type=float, default=0.80,
                    help="Minimum rect size as fraction of full extent (default: 0.80)")
    ap.add_argument("--max-shrink-ratio-row", type=float, default=None,
                    help="Override max-shrink-ratio for vertical/row axis")
    ap.add_argument("--max-shrink-ratio-col", type=float, default=None,
                    help="Override max-shrink-ratio for horizontal/col axis")
    ap.add_argument("--min-margin-px", type=int, default=2)
    ap.add_argument("--max-margin-m", type=float, default=20.0)
    ap.add_argument("--crop-extra-top", type=float, default=0.0,
                    help="Hard crop extra metres from top/上 (positive=shrink, negative=expand)")
    ap.add_argument("--crop-extra-bottom", type=float, default=0.0,
                    help="Hard crop extra metres from bottom/下")
    ap.add_argument("--crop-extra-left", type=float, default=0.0,
                    help="Hard crop extra metres from left/左")
    ap.add_argument("--crop-extra-right", type=float, default=0.0,
                    help="Hard crop extra metres from right/右")
    ap.add_argument("--crop-extra-top-px", type=int, default=0,
                    help="Hard crop extra pixels from top/上 (CRS-agnostic, positive=shrink)")
    ap.add_argument("--crop-extra-bottom-px", type=int, default=0,
                    help="Hard crop extra pixels from bottom/下")
    ap.add_argument("--crop-extra-left-px", type=int, default=0,
                    help="Hard crop extra pixels from left/左")
    ap.add_argument("--crop-extra-right-px", type=int, default=0,
                    help="Hard crop extra pixels from right/右")
    ap.add_argument(
        "--weak-edge-inset-px",
        type=int,
        default=DEFAULT_WEAK_EDGE_INSET_PX,
        help="Keep at least this many pixels cropped from the full orthomosaic "
             f"on every side after expand (default {DEFAULT_WEAK_EDGE_INSET_PX}; 0=off)",
    )
    ap.add_argument("--is-geo", action="store_true",
                    help="Points are in geographic CRS (overrides file header)")
    ap.add_argument("--mode", choices=["auto", "rect"], default="auto",
                    help="auto: axis-aligned rectangular footprints are cropped, "
                         "others are SKIPPED; rect: force axis-aligned crop")
    ap.add_argument("--mask-threshold", type=float, default=0.15,
                    help="Confidence threshold for the footprint mask (default: 0.15)")
    ap.add_argument("--rect-threshold", type=float, default=0.95,
                    help="auto: footprint rect_ratio >= this -> rect crop, "
                         "otherwise skip (default: 0.95)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    result = run_worker(
        points_path=args.points,
        input_tiff=args.tiff,
        output_tiff=args.output,
        cameras_path=args.cameras,
        cell_size=args.cell_size,
        confidence_threshold=args.confidence_threshold,
        confidence_threshold_top=args.stop_threshold_top,
        confidence_threshold_bottom=args.stop_threshold_bottom,
        confidence_threshold_left=args.stop_threshold_left,
        confidence_threshold_right=args.stop_threshold_right,
        max_shrink_ratio=args.max_shrink_ratio,
        max_shrink_ratio_row=args.max_shrink_ratio_row,
        max_shrink_ratio_col=args.max_shrink_ratio_col,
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
        dry_run=args.dry_run,
    )
    sys.exit(0 if result else 1)
