#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Smart ROI engine — multi-source fusion, connectivity analysis,
maximum valid-coverage rectangle fitting, and GDAL synchronised crop.

After the density / coverage / NoData maps have been built by
:mod:`point_cloud_density`, this module:

  1. **Fuses** the sources into a unified confidence map.
  2. **Thresholds** the confidence map → binary valid-region mask.
  3. **Labels connected components** and keeps the largest
     (the continuous main data body).
  4. **Searches for the maximum-area inscribed rectangle** whose
     valid-pixel fraction exceeds a coverage threshold.
  5. **Applies an adaptive safety margin** derived from GSD and
     edge confidence (no fixed 5–10 m buffer).
  6. **Crops the 4-band GeoTIFF** via ``gdal_translate -projwin``,
     guaranteeing all bands share the same extent / resolution /
     transform / CRS.

Typical call chain::

    from Metashape_Workflow.point_cloud_density import gather_multi_source_data
    from smart_crop import fuse_and_find_roi, crop_to_roi

    sources = gather_multi_source_data(chunk, tiff_path)
    roi      = fuse_and_find_roi(sources, ortho_gsd=0.05)
    crop_to_roi(tiff_path, output_path, roi)
"""

import math
import os
import sys
from typing import Dict, List, Optional, Tuple

import numpy as np

try:
    from scipy import ndimage
except ImportError:
    ndimage = None


# ======================================================================
# Source weighting & fusion
# ======================================================================

# Default weights for the three sources (can be tuned)
DEFAULT_SOURCE_WEIGHTS = {
    "pc_density": 0.35,     # point-cloud density
    "cam_coverage": 0.30,   # camera footprint overlap
    "nodata": 0.35,         # 4-band NoData mask
}


def _normalise(arr: np.ndarray) -> np.ndarray:
    """Scale array values to [0, 1], handling the all-zero case."""
    vmin = arr.min()
    vmax = arr.max()
    if vmax - vmin < 1e-12:
        return np.zeros_like(arr, dtype=np.float64)
    return (arr - vmin) / (vmax - vmin)


def fuse_sources(
    pc_density: np.ndarray,
    cam_coverage: np.ndarray,
    nodata_mask: Optional[np.ndarray] = None,
    weights: Optional[Dict[str, float]] = None,
) -> np.ndarray:
    """Fuse multiple data sources into a single confidence map in [0, 1].

    Parameters
    ----------
    pc_density : (R, C) ndarray
        Point-cloud density per cell.
    cam_coverage : (R, C) ndarray
        Camera overlap count per cell.
    nodata_mask : (R, C) ndarray or None
        Fraction of valid (non-nodata) pixels per cell, in [0, 1].
    weights : dict or None
        Per-source weights; defaults to ``DEFAULT_SOURCE_WEIGHTS``.

    Returns
    -------
    confidence : (R, C) ndarray in [0, 1].
    """
    if weights is None:
        weights = DEFAULT_SOURCE_WEIGHTS

    shape = pc_density.shape
    total = np.zeros(shape, dtype=np.float64)
    w_sum = 0.0

    # PC density
    w = weights.get("pc_density", 0.0)
    if w > 0 and pc_density is not None:
        total += w * _normalise(pc_density.astype(np.float64))
        w_sum += w

    # Camera coverage
    w = weights.get("cam_coverage", 0.0)
    if w > 0 and cam_coverage is not None:
        total += w * _normalise(cam_coverage.astype(np.float64))
        w_sum += w

    # NoData mask
    w = weights.get("nodata", 0.0)
    if w > 0 and nodata_mask is not None:
        total += w * nodata_mask.astype(np.float64)
        w_sum += w

    if w_sum > 0:
        total /= w_sum

    return np.clip(total, 0.0, 1.0)


# ======================================================================
# Connectivity analysis
# ======================================================================

def find_main_data_body(
    confidence: np.ndarray,
    threshold: float = 0.15,
    min_area_ratio: float = 0.01,
    fill_holes_iterations: int = 2,
) -> np.ndarray:
    """Binarise confidence, isolate the largest connected component.

    1. Threshold → binary mask.
    2. Morphological closing to fill small holes.
    3. Label connected components.
    4. Keep the largest (by area) → the *main data body*.
    5. Optionally fill remaining interior holes.

    Parameters
    ----------
    confidence : (R, C) ndarray
    threshold : float
    min_area_ratio : float
        Minimum fraction of total cells a component must have to be kept.
    fill_holes_iterations : int
        Rounds of binary closing on the final mask.

    Returns
    -------
    mask : (R, C) bool ndarray.
    """
    if ndimage is None:
        raise RuntimeError("scipy.ndimage is required for connectivity analysis")

    total_cells = confidence.size

    # --- binarise ---
    raw_mask = confidence >= threshold
    valid_pct = 100.0 * raw_mask.sum() / max(1, total_cells)
    print(f"  [Fusion] confidence ≥ {threshold}: {raw_mask.sum()}/{total_cells} "
          f"cells ({valid_pct:.1f}%)")

    if not raw_mask.any():
        print("  [Fusion] WARNING: no cells above threshold — using all cells")
        return np.ones(confidence.shape, dtype=bool)

    # --- initial clean-up ---
    se = np.ones((3, 3), dtype=bool)
    mask = ndimage.binary_closing(raw_mask, se, iterations=1)
    mask = ndimage.binary_opening(mask, se, iterations=1)

    # --- label components ---
    labeled, num_features = ndimage.label(mask)
    if num_features == 0:
        return mask

    sizes = ndimage.sum(np.ones_like(mask, dtype=int), labeled,
                        index=range(1, num_features + 1))
    min_cells = max(1, int(total_cells * min_area_ratio))

    # Keep components above the size threshold
    keep_labels = [i + 1 for i, s in enumerate(sizes) if s >= min_cells]
    kept_mask = np.isin(labeled, keep_labels)

    if not kept_mask.any():
        # Keep at least the largest
        largest = int(np.argmax(sizes)) + 1
        kept_mask = labeled == largest

    print(f"  [Connectivity] {num_features} components, "
          f"{len(keep_labels)} kept "
          f"(largest: {sizes.max():,} cells, min: {min_cells})")

    # --- fill interior holes ---
    for _ in range(fill_holes_iterations):
        kept_mask = ndimage.binary_closing(kept_mask, se, iterations=1)

    # Fill holes completely
    kept_mask = ndimage.binary_fill_holes(kept_mask)

    # Final opening to clean edges
    kept_mask = ndimage.binary_opening(kept_mask, se, iterations=1)

    final_pct = 100.0 * kept_mask.sum() / max(1, total_cells)
    print(f"  [Connectivity] final mask: {kept_mask.sum()} cells "
          f"({final_pct:.1f}%)")

    return kept_mask


# ======================================================================
# Maximum valid-coverage rectangle search
# ======================================================================

def _largest_rectangle_in_histogram(heights: np.ndarray) -> Tuple[int, int, int, int]:
    """Largest rectangle in a histogram (classic O(n) stack algorithm).

    Returns (area, left_idx, right_idx, height).
    """
    n = len(heights)
    stack = []
    max_area = 0
    best = (0, 0, 0, 0)  # area, left, right, height

    for i in range(n + 1):
        h = heights[i] if i < n else 0
        while stack and heights[stack[-1]] > h:
            height = heights[stack.pop()]
            left = stack[-1] if stack else -1
            width = i - left - 1
            area = width * height
            if area > max_area:
                max_area = area
                best = (area, left + 1, i - 1, height)
        stack.append(i)

    return best


def find_maximum_coverage_rectangle(
    valid_mask: np.ndarray,
    min_coverage: float = 0.85,
    min_aspect_ratio: float = 0.1,
) -> Dict:
    """Find the maximum-area axis-aligned rectangle inside the valid mask.

    Uses a histogram-based O(R × C) algorithm that, for each row, computes
    the maximum rectangle ending at that row.  The rectangle is then
    expanded as far as possible while maintaining ≥ *min_coverage* valid
    cells.

    Parameters
    ----------
    valid_mask : (R, C) bool ndarray.
    min_coverage : float
        Minimum fraction of valid cells inside the rectangle.
    min_aspect_ratio : float
        Minimum width/height or height/width ratio to avoid degenerate
        slivers.

    Returns
    -------
    dict with keys: row_min, row_max, col_min, col_max, coverage, area_cells.
    """
    R, C = valid_mask.shape
    heights = np.zeros(C, dtype=np.int32)
    best_area = 0
    best_rect = (0, 0, 0, 0)  # r_min, r_max, c_min, c_max

    for r in range(R):
        # Update histogram: height of consecutive valid cells ending at row r
        for c in range(C):
            if valid_mask[r, c]:
                heights[c] += 1
            else:
                heights[c] = 0

        # Find largest rectangle in this histogram
        area, c_min, c_max, height = _largest_rectangle_in_histogram(heights)
        if area > best_area:
            r_min = r - height + 1
            r_max = r
            # Check coverage
            rect_mask = valid_mask[r_min:r_max + 1, c_min:c_max + 1]
            coverage = float(rect_mask.mean()) if rect_mask.size > 0 else 0.0
            if coverage >= min_coverage:
                best_area = area
                best_rect = (r_min, r_max, c_min, c_max)

    r_min, r_max, c_min, c_max = best_rect

    if best_area == 0:
        # Fallback: use AABB of valid mask
        rows_with = np.any(valid_mask, axis=1)
        cols_with = np.any(valid_mask, axis=0)
        r_min = int(np.where(rows_with)[0][0]) if rows_with.any() else 0
        r_max = int(np.where(rows_with)[0][-1]) if rows_with.any() else R - 1
        c_min = int(np.where(cols_with)[0][0]) if cols_with.any() else 0
        c_max = int(np.where(cols_with)[0][-1]) if cols_with.any() else C - 1
        print("  [Rect] Fallback to valid-region AABB")
    else:
        # Expand rectangle greedily while maintaining coverage
        r_min, r_max, c_min, c_max = _expand_rectangle(
            valid_mask, r_min, r_max, c_min, c_max, min_coverage,
        )

    rect_cells = (r_max - r_min + 1) * (c_max - c_min + 1)
    rect_valid = float(valid_mask[r_min:r_max + 1, c_min:c_max + 1].mean())
    width_cells = c_max - c_min + 1
    height_cells = r_max - r_min + 1

    print(f"  [Rect] rows [{r_min}, {r_max}] cols [{c_min}, {c_max}] "
          f"({width_cells}×{height_cells} cells), "
          f"coverage={rect_valid:.1%}")

    return {
        "row_min": r_min,
        "row_max": r_max,
        "col_min": c_min,
        "col_max": c_max,
        "coverage": rect_valid,
        "area_cells": rect_cells,
        "width_cells": width_cells,
        "height_cells": height_cells,
    }


def _expand_rectangle(
    valid_mask: np.ndarray,
    r_min: int, r_max: int, c_min: int, c_max: int,
    min_coverage: float,
) -> Tuple[int, int, int, int]:
    """Greedily expand a rectangle while keeping coverage ≥ min_coverage."""
    R, C = valid_mask.shape
    improved = True
    while improved:
        improved = False
        # Try each direction
        candidates = []
        if r_min > 0:
            candidates.append(("top", r_min - 1, r_max, c_min, c_max))
        if r_max < R - 1:
            candidates.append(("bottom", r_min, r_max + 1, c_min, c_max))
        if c_min > 0:
            candidates.append(("left", r_min, r_max, c_min - 1, c_max))
        if c_max < C - 1:
            candidates.append(("right", r_min, r_max, c_min, c_max + 1))

        for _, nr_min, nr_max, nc_min, nc_max in candidates:
            patch = valid_mask[nr_min:nr_max + 1, nc_min:nc_max + 1]
            if float(patch.mean()) >= min_coverage:
                r_min, r_max, c_min, c_max = nr_min, nr_max, nc_min, nc_max
                improved = True
                break  # restart scanning
    return r_min, r_max, c_min, c_max


# ======================================================================
# Adaptive safety margin (replaces fixed 5–10 m buffer)
# ======================================================================

def compute_adaptive_margin(
    confidence: np.ndarray,
    valid_mask: np.ndarray,
    rect: Dict,
    ortho_gsd: float,
    min_margin_pixels: int = 2,
    max_margin_metres: float = 20.0,
) -> float:
    """Compute an adaptive safety margin based on GSD and edge confidence.

    The margin is:
        margin = GSD × max(min_margin_pixels, ceil(1 / edge_confidence))

    where *edge_confidence* is the mean confidence value along the four
    edges of the rectangle.  High-confidence edges need less buffer;
    low-confidence edges get more.

    The result is clamped to [GSD×min_margin_pixels, max_margin_metres].

    Parameters
    ----------
    confidence : (R, C) ndarray in [0, 1].
    valid_mask : (R, C) bool ndarray.
    rect : dict from :func:`find_maximum_coverage_rectangle`.
    ortho_gsd : float
        Orthomosaic ground sample distance in **metres per pixel**.
    min_margin_pixels : int
    max_margin_metres : float

    Returns
    -------
    float — safety margin in **grid-cell units** (not metres).
    """
    r_min, r_max = rect["row_min"], rect["row_max"]
    c_min, c_max = rect["col_min"], rect["col_max"]

    # Collect confidence along the rectangle boundary
    edge_vals = []
    if r_min > 0:
        edge_vals.append(confidence[r_min - 1, c_min:c_max + 1])
    if r_max < confidence.shape[0] - 1:
        edge_vals.append(confidence[r_max + 1, c_min:c_max + 1])
    if c_min > 0:
        edge_vals.append(confidence[r_min:r_max + 1, c_min - 1])
    if c_max < confidence.shape[1] - 1:
        edge_vals.append(confidence[r_min:r_max + 1, c_max + 1])

    if edge_vals:
        all_edge = np.concatenate([v.ravel() for v in edge_vals])
        edge_conf = float(np.mean(all_edge)) if len(all_edge) > 0 else 0.5
    else:
        edge_conf = 0.5

    # Adaptive formula
    if edge_conf > 0.01:
        margin_pixels = max(min_margin_pixels, int(math.ceil(1.0 / edge_conf)))
    else:
        margin_pixels = int(math.ceil(max_margin_metres / max(0.001, ortho_gsd)))

    margin_metres = ortho_gsd * margin_pixels
    margin_metres = min(max_margin_metres, max(ortho_gsd * min_margin_pixels, margin_metres))

    print(f"  [Margin] edge_confidence={edge_conf:.3f} → "
          f"{margin_pixels} px = {margin_metres:.2f} m "
          f"(GSD={ortho_gsd:.4f} m/px)")

    return margin_metres


# ======================================================================
# ROI → geographic window
# ======================================================================

def _grid_rect_to_metric_extent(
    rect: Dict,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    margin_metres: float,
) -> Tuple[float, float, float, float]:
    """Convert a grid-space rectangle (+ margin) to metric extent."""
    r_min, r_max = rect["row_min"], rect["row_max"]
    c_min, c_max = rect["col_min"], rect["col_max"]

    xmin = float(x_edges[c_min]) - margin_metres
    xmax = float(x_edges[c_max + 1]) + margin_metres
    ymin = float(y_edges[r_min]) - margin_metres
    ymax = float(y_edges[r_max + 1]) + margin_metres

    # Clamp to grid extent
    xmin = max(float(x_edges[0]), xmin)
    xmax = min(float(x_edges[-1]), xmax)
    ymin = max(float(y_edges[0]), ymin)
    ymax = min(float(y_edges[-1]), ymax)

    return xmin, xmax, ymin, ymax


def _degrees_to_metres(dx_deg, dy_deg, ref_lat):
    lat_rad = math.radians(ref_lat)
    return dx_deg * 111320.0 * math.cos(lat_rad), dy_deg * 111320.0


def _metres_to_degrees(dx_m, dy_m, ref_lat):
    lat_rad = math.radians(ref_lat)
    cos_lat = max(0.001, math.cos(lat_rad))
    return dx_m / (111320.0 * cos_lat), dy_m / 111320.0


def metric_extent_to_projwin(
    metric_extent: Tuple[float, float, float, float],
    center_geo: Tuple[float, float],
    ref_lat: float,
    is_geographic: bool,
) -> Tuple[float, float, float, float]:
    """Convert a metric extent to a GDAL ``-projwin`` (ulx uly lrx lry).

    When *is_geographic*, the metric deltas are converted back to degrees
    relative to *center_geo*.
    """
    xmin_m, xmax_m, ymin_m, ymax_m = metric_extent

    if is_geographic:
        dxmin, dymin = _metres_to_degrees(xmin_m, ymin_m, ref_lat)
        dxmax, dymax = _metres_to_degrees(xmax_m, ymax_m, ref_lat)
        ulx = center_geo[0] + dxmin
        lrx = center_geo[0] + dxmax
        uly = center_geo[1] + dymax
        lry = center_geo[1] + dymin
    else:
        ulx, lrx = xmin_m, xmax_m
        uly, lry = ymax_m, ymin_m

    return ulx, uly, lrx, lry


# ======================================================================
# GDAL synchronised crop
# ======================================================================

def _read_georef(tiff_path: str) -> Dict:
    """Read geotransform + dimensions from a GeoTIFF via GDAL."""
    from osgeo import gdal
    ds = gdal.Open(tiff_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Cannot open: {tiff_path}")
    gt = ds.GetGeoTransform()
    w = ds.RasterXSize
    h = ds.RasterYSize
    bands = ds.RasterCount
    ds = None
    return {
        "geotransform": gt,
        "width": w, "height": h,
        "bands": bands,
        "pixel_w": abs(gt[1]),
        "pixel_h": abs(gt[5]),
        "origin_x": gt[0],
        "origin_y": gt[3],
    }


def crop_tiff_projwin(
    input_tiff: str,
    output_tiff: str,
    projwin: Tuple[float, float, float, float],
) -> bool:
    """Crop a GeoTIFF with ``gdal_translate -projwin``.

    All bands are processed together → output bands are strictly synchronised
    in extent, resolution, transform, and CRS.
    """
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
    print(f"  [GDAL] crop: {in_mb:.1f} MB → {out_mb:.1f} MB")

    # Verify 4-band consistency
    out_ref = _read_georef(output_tiff)
    print(f"  [Verify] output: {out_ref['width']}×{out_ref['height']} px, "
          f"{out_ref['bands']} bands, "
          f"pixel {out_ref['pixel_w']:.4f}×{out_ref['pixel_h']:.4f}")

    return True


# ======================================================================
# Top-level: fuse & find ROI
# ======================================================================

def fuse_and_find_roi(
    sources: Dict,
    ortho_gsd: float = 0.05,
    confidence_threshold: float = 0.15,
    min_coverage: float = 0.85,
    weights: Optional[Dict[str, float]] = None,
) -> Optional[Dict]:
    """Run the full multi-source fusion → ROI pipeline.

    Parameters
    ----------
    sources : dict
        Output of :func:`point_cloud_density.gather_multi_source_data`.
    ortho_gsd : float
        Orthomosaic GSD in metres/pixel (e.g. 0.05 for 5 cm).
    confidence_threshold : float
        Threshold for binarising the confidence map.
    min_coverage : float
        Minimum valid-cell fraction inside the fitted rectangle.
    weights : dict or None
        Source weights for fusion.

    Returns
    -------
    dict with keys:
        projwin, grid_rect, confidence, valid_mask, margin_metres,
        metric_extent, sources
    Or None on failure.
    """
    if sources is None:
        print("No source data for fusion")
        return None

    grid = sources["grid"]
    pc_density = sources["pc_density"]
    cam_coverage = sources["cam_coverage"]
    nodata_mask = sources.get("nodata_mask")

    # --- 1. Multi-source fusion ---
    print("\n--- Step 1: Multi-source fusion ---")
    confidence = fuse_sources(pc_density, cam_coverage, nodata_mask, weights)

    # --- 2. Connectivity → main data body ---
    print("\n--- Step 2: Connectivity analysis ---")
    valid_mask = find_main_data_body(confidence, threshold=confidence_threshold)

    # --- 3. Maximum valid-coverage rectangle ---
    print("\n--- Step 3: Maximum-coverage rectangle ---")
    rect = find_maximum_coverage_rectangle(valid_mask, min_coverage=min_coverage)

    # --- 4. Adaptive safety margin ---
    print("\n--- Step 4: Adaptive safety margin ---")
    margin_metres = compute_adaptive_margin(
        confidence, valid_mask, rect, ortho_gsd,
    )
    # Convert margin from metres to grid-cell units (approx)
    cell_size = grid["cell_size"]

    # --- 5. Metric extent → projwin ---
    print("\n--- Step 5: Compute crop window ---")
    metric_extent = _grid_rect_to_metric_extent(
        rect, grid["x_edges"], grid["y_edges"], margin_metres,
    )

    projwin = metric_extent_to_projwin(
        metric_extent,
        sources["center_geo"],
        sources["ref_lat"],
        sources["is_geographic"],
    )

    width_m = metric_extent[1] - metric_extent[0]
    height_m = metric_extent[3] - metric_extent[2]
    print(f"  Crop window: [{metric_extent[0]:.1f}, {metric_extent[1]:.1f}] × "
          f"[{metric_extent[2]:.1f}, {metric_extent[3]:.1f}] m "
          f"({width_m:.1f}×{height_m:.1f} m)")
    print(f"  ProjWin: ulx={projwin[0]:.8f} uly={projwin[1]:.8f} "
          f"lrx={projwin[2]:.8f} lry={projwin[3]:.8f}")

    return {
        "projwin": projwin,
        "grid_rect": rect,
        "confidence": confidence,
        "valid_mask": valid_mask,
        "margin_metres": margin_metres,
        "metric_extent": metric_extent,
        "sources": sources,
    }


# ======================================================================
# Top-level: crop to ROI
# ======================================================================

def crop_to_roi(
    input_tiff: str,
    output_tiff: str,
    roi: Dict,
    dry_run: bool = False,
) -> Optional[str]:
    """Apply a Smart ROI crop to a multi-band GeoTIFF.

    Parameters
    ----------
    input_tiff : str
    output_tiff : str
    roi : dict
        Output of :func:`fuse_and_find_roi`.
    dry_run : bool

    Returns
    -------
    str — output path, or None.
    """
    projwin = roi["projwin"]

    if dry_run:
        print(f"\n  [DRY RUN] would crop {input_tiff}")
        print(f"    projwin: {projwin[0]:.8f} {projwin[1]:.8f} "
              f"{projwin[2]:.8f} {projwin[3]:.8f}")
        print(f"    → {output_tiff}")
        return output_tiff

    out_dir = os.path.dirname(output_tiff)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    print(f"\n  Cropping: {input_tiff} → {output_tiff}")
    crop_tiff_projwin(input_tiff, output_tiff, projwin)

    # Verify output integrity
    in_ref = _read_georef(input_tiff)
    out_ref = _read_georef(output_tiff)
    if out_ref["bands"] != in_ref["bands"]:
        print(f"  ⚠ Band count mismatch: {in_ref['bands']}→{out_ref['bands']}")

    print(f"\n  ✓ Smart ROI crop complete: {output_tiff}")
    return output_tiff


# ======================================================================
# Convenience: all-in-one
# ======================================================================

def smart_crop_pipeline(
    chunk,
    input_tiff: str,
    output_tiff: Optional[str] = None,
    cell_size: float = 2.0,
    ortho_gsd: float = 0.05,
    confidence_threshold: float = 0.15,
    min_coverage: float = 0.85,
    use_dense: bool = True,
    max_points: int = 500_000,
    weights: Optional[Dict[str, float]] = None,
    dry_run: bool = False,
) -> Optional[Dict]:
    """End-to-end Smart ROI crop (gather → fuse → rect → crop).

    This is the simplest entry point for most use cases.
    """
    if output_tiff is None:
        base, ext = os.path.splitext(input_tiff)
        output_tiff = f"{base}_cropped{ext or '.tif'}"

    from Metashape_Workflow.point_cloud_density import gather_multi_source_data

    # Phase A: gather
    sources = gather_multi_source_data(
        chunk,
        ortho_tiff_path=input_tiff,
        cell_size=cell_size,
        use_dense=use_dense,
        max_points=max_points,
    )
    if sources is None:
        return None

    # Phase B: fuse & ROI
    roi = fuse_and_find_roi(
        sources,
        ortho_gsd=ortho_gsd,
        confidence_threshold=confidence_threshold,
        min_coverage=min_coverage,
        weights=weights,
    )
    if roi is None:
        return None

    # Phase C: crop
    crop_to_roi(input_tiff, output_tiff, roi, dry_run=dry_run)

    return {
        "input": input_tiff,
        "output": output_tiff,
        "roi": roi,
        "sources": sources,
    }
