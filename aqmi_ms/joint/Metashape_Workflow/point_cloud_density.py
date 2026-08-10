#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-source point cloud & camera coverage analysis for Smart ROI.

Provides Metashape-dependent data extraction for the Smart ROI pipeline:
  1. Dense / sparse point cloud → 2-D density grid
  2. Camera ground-footprint coverage
  3. 4-band NoData mask from exported orthomosaic

All density / coverage maps are output as 2-D numpy arrays sharing a
common metric grid so the fusion engine in ``smart_crop.py`` can combine
them into a unified confidence map.
"""

import math
import os
from typing import Dict, List, Optional, Tuple

import Metashape
import numpy as np

try:
    from scipy import ndimage
    from scipy.spatial import KDTree
except ImportError:
    ndimage = None
    KDTree = None


# ======================================================================
# Coordinate helpers
# ======================================================================

def _degrees_to_metres(dx_deg, dy_deg, ref_lat):
    lat_rad = math.radians(ref_lat)
    return dx_deg * 111320.0 * math.cos(lat_rad), dy_deg * 111320.0


def _metres_to_degrees(dx_m, dy_m, ref_lat):
    lat_rad = math.radians(ref_lat)
    cos_lat = max(0.001, math.cos(lat_rad))
    return dx_m / (111320.0 * cos_lat), dy_m / 111320.0


# ======================================================================
# Point-cloud extraction
# ======================================================================

def extract_points_xyz(
    chunk,
    use_dense: bool = True,
    max_points: int = 500_000,
) -> Optional[np.ndarray]:
    """Extract 3-D point coordinates (X, Y, Z) from a Metashape chunk.

    Returns ndarray of shape (N, 3) or None.
    """
    pts = _read_dense_cloud_xyz(chunk) if use_dense else None
    source = "dense cloud"

    if pts is None or len(pts) == 0:
        pts = _read_tie_points_xyz(chunk)
        source = "sparse tie points"

    if pts is None or len(pts) == 0:
        print("  [PC] No points available")
        return None

    print(f"  [PC] {len(pts):,} points from {source}")

    if max_points and len(pts) > max_points:
        rng = np.random.default_rng(42)
        idx = rng.choice(len(pts), max_points, replace=False)
        pts = pts[idx]
        print(f"  [PC] Sub-sampled to {max_points:,}")

    return pts


def _read_dense_cloud_xyz(chunk) -> Optional[np.ndarray]:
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
        chunks = []
        step = 200_000
        while True:
            batch = reader.read(step)
            if len(batch) == 0:
                break
            coords = np.array(
                [[float(p.position.x), float(p.position.y), float(p.position.z)]
                 for p in batch],
                dtype=np.float64,
            )
            chunks.append(coords)
        reader.close()
        reader = None
        return np.vstack(chunks) if chunks else None
    except Exception as exc:
        print(f"  [PC] Warning: dense-cloud read failed: {exc}")
        return None
    finally:
        if reader is not None:
            reader = None


def _read_tie_points_xyz(chunk) -> Optional[np.ndarray]:
    tp = getattr(chunk, "tie_points", None)
    if tp is None:
        return None
    points = getattr(tp, "points", None)
    if points is None or len(points) == 0:
        return None

    coords = []
    for pt in points:
        if not pt.valid:
            continue
        c = getattr(pt, "coord", None)
        if c is not None:
            coords.append([float(c.x), float(c.y), float(c.z)])
    return np.array(coords, dtype=np.float64) if coords else None


# ======================================================================
# Source 1: Point-cloud density grid
# ======================================================================

def build_point_cloud_density_grid(
    points_xy: np.ndarray,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    smooth_sigma: float = 1.0,
) -> np.ndarray:
    """2-D histogram of point counts per cell, Gaussian-smoothed.

    Parameters
    ----------
    points_xy : (N, 2) ndarray in metric coordinates.
    x_edges, y_edges : 1-D edge arrays defining the grid.
    smooth_sigma : Gaussian sigma in cell units.

    Returns
    -------
    ndarray (rows × cols) of smoothed density.
    """
    grid, _, _ = np.histogram2d(points_xy[:, 0], points_xy[:, 1],
                                bins=[x_edges, y_edges])
    grid = grid.T  # rows × cols

    if smooth_sigma > 0 and ndimage is not None:
        grid = ndimage.gaussian_filter(grid.astype(np.float64),
                                       sigma=smooth_sigma)

    print(f"  [PC density] grid {grid.shape[0]}×{grid.shape[1]}, "
          f"max={grid.max():.1f}, mean={grid[grid>0].mean():.1f} pts/cell")
    return grid


# ======================================================================
# Source 2: Camera ground-footprint coverage
# ======================================================================

def _estimate_ground_footprint_radius(camera, default_altitude=100.0):
    """Estimate a circular ground-footprint radius (metres) for one camera.

    Uses the sensor's focal length, pixel size, image dimensions, and the
    camera's altitude above the mean terrain.  Returns the radius of a
    circle that approximates the image footprint.
    """
    sensor = getattr(camera, "sensor", None)
    if sensor is None:
        return None

    # Focal length (mm → m)
    calib = getattr(sensor, "calibration", None)
    focal_mm = None
    if calib is not None:
        focal_mm = getattr(calib, "f", None)
    if focal_mm is None:
        focal_mm = getattr(sensor, "focal_length", None)
    if focal_mm is None:
        return None
    focal_m = float(focal_mm) / 1000.0

    # Pixel size (mm → m)
    pixel_size_mm = getattr(sensor, "pixel_size", None)
    if pixel_size_mm is None:
        return None
    pixel_size_m = float(pixel_size_mm) / 1000.0

    # Image dimensions
    width = getattr(sensor, "width", None)
    height = getattr(sensor, "height", None)
    if width is None or height is None:
        return None

    sensor_w_m = float(width) * pixel_size_m
    sensor_h_m = float(height) * pixel_size_m

    # Altitude — try to get it from the camera reference
    alt = default_altitude
    ref = getattr(camera, "reference", None)
    if ref is not None:
        loc = getattr(ref, "location", None)
        if loc is not None:
            for attr in ("z", "alt"):
                v = getattr(loc, attr, None)
                if v is not None:
                    try:
                        alt = float(v)
                        break
                    except (TypeError, ValueError):
                        pass

    if alt <= 0 or focal_m <= 0:
        return None

    # Ground footprint dimensions
    gsd_w = (sensor_w_m / focal_m) * alt  # metres
    gsd_h = (sensor_h_m / focal_m) * alt

    # Radius of circle that approximates the footprint
    radius = math.sqrt(gsd_w ** 2 + gsd_h ** 2) / 2.0
    return radius


def _camera_ground_center(camera):
    """Return the (x, y) ground coordinate of a camera in chunk CRS."""
    ref = getattr(camera, "reference", None)
    if ref is None:
        return None
    loc = getattr(ref, "location", None)
    if loc is None:
        return None
    x = getattr(loc, "x", None)
    y = getattr(loc, "y", None)
    if x is None or y is None:
        return None
    return (float(x), float(y))


def build_camera_coverage_grid(
    chunk,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    only_enabled: bool = True,
    only_aligned: bool = True,
    geo_to_metric_shift: Optional[Tuple[float, float]] = None,
    ref_lat: float = 0.0,
) -> np.ndarray:
    """Count how many cameras overlap each grid cell (approximate footprints).

    For performance, each camera's ground footprint is modelled as a disc
    whose radius is estimated from the sensor geometry and flight altitude.

    Parameters
    ----------
    geo_to_metric_shift : (lon0, lat0) or None
        If the grid is in metric space but camera positions are geographic,
        pass the geographic centre so positions can be converted.
    ref_lat : float
        Reference latitude for degree→metre conversion.

    Returns
    -------
    ndarray (rows × cols) of camera overlap count.
    """
    rows = len(y_edges) - 1
    cols = len(x_edges) - 1
    cell_size_x = float(x_edges[1] - x_edges[0])
    cell_size_y = float(y_edges[1] - y_edges[0])
    coverage = np.zeros((rows, cols), dtype=np.int32)

    do_shift = geo_to_metric_shift is not None

    cameras = list(getattr(chunk, "cameras", []) or [])
    processed = 0
    skipped = 0

    for cam in cameras:
        if only_enabled and not getattr(cam, "enabled", True):
            skipped += 1
            continue
        if only_aligned and getattr(cam, "transform", None) is None:
            skipped += 1
            continue

        center = _camera_ground_center(cam)
        if center is None:
            skipped += 1
            continue

        radius = _estimate_ground_footprint_radius(cam)
        if radius is None:
            skipped += 1
            continue

        cx, cy = center

        # Convert from geographic (lon,lat) to metric if needed
        if do_shift:
            lon0, lat0 = geo_to_metric_shift
            cx, cy = _degrees_to_metres(cx - lon0, cy - lat0, ref_lat)

        # Bounding box of the disc in grid coordinates
        col_min = int(math.floor((cx - radius - x_edges[0]) / cell_size_x))
        col_max = int(math.ceil((cx + radius - x_edges[0]) / cell_size_x))
        row_min = int(math.floor((cy - radius - y_edges[0]) / cell_size_y))
        row_max = int(math.ceil((cy + radius - y_edges[0]) / cell_size_y))

        col_min = max(0, col_min)
        col_max = min(cols - 1, col_max)
        row_min = max(0, row_min)
        row_max = min(rows - 1, row_max)

        if col_min > col_max or row_min > row_max:
            skipped += 1
            continue

        # Mark cells within the disc
        for r in range(row_min, row_max + 1):
            cell_cy = y_edges[r] + cell_size_y / 2.0
            dy = cell_cy - cy
            dy_sq = dy * dy
            for c in range(col_min, col_max + 1):
                cell_cx = x_edges[c] + cell_size_x / 2.0
                dx = cell_cx - cx
                if dx * dx + dy_sq <= radius * radius:
                    coverage[r, c] += 1

        processed += 1

    print(f"  [Cam coverage] {processed} cameras processed, "
          f"{skipped} skipped, max overlap={coverage.max()}")
    return coverage


# ======================================================================
# Source 3: 4-band NoData mask
# ======================================================================

def build_nodata_mask_from_tiff(
    tiff_path: str,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    nodata_value: float = 0.0,
    band_count: int = 4,
) -> Optional[np.ndarray]:
    """Read a multi-band GeoTIFF and produce a binary valid-data mask.

    A grid cell is considered *valid* only when **all** required bands
    have a non-nodata value at that location.  The mask is resampled to
    match the density-grid coordinate system.

    Returns
    -------
    ndarray (rows × cols) of float in [0, 1] — fraction of valid pixels
    within each grid cell, or None if the TIFF cannot be read.
    """
    try:
        from osgeo import gdal
    except ImportError:
        print("  [NoData] osgeo.gdal not available — skipping TIFF mask")
        return None

    if not os.path.exists(tiff_path):
        print(f"  [NoData] TIFF not found: {tiff_path}")
        return None

    ds = gdal.Open(tiff_path, gdal.GA_ReadOnly)
    if ds is None:
        print(f"  [NoData] Cannot open: {tiff_path}")
        return None

    rows = len(y_edges) - 1
    cols = len(x_edges) - 1
    mask = np.zeros((rows, cols), dtype=np.float64)
    weight = np.zeros((rows, cols), dtype=np.float64)

    gt = ds.GetGeoTransform()
    tiff_cols = ds.RasterXSize
    tiff_rows = ds.RasterYSize

    # Read all bands and build a per-pixel valid mask
    actual_bands = ds.RasterCount
    bands_to_check = min(band_count, actual_bands)

    # Read first band to get dimensions
    band_data = ds.GetRasterBand(1).ReadAsArray()
    if band_data is None:
        ds = None
        return None

    pixel_valid = np.ones(band_data.shape, dtype=bool)
    for b in range(1, bands_to_check + 1):
        arr = ds.GetRasterBand(b).ReadAsArray()
        if arr is None:
            continue
        pixel_valid &= (~np.isnan(arr)) & (arr != nodata_value) & (arr > -1e30)

    ds = None

    # Map each TIFF pixel to the density grid
    # geotransform: (origin_x, pixel_w, 0, origin_y, 0, -pixel_h)
    pixel_w = gt[1]
    pixel_h = abs(gt[5])
    origin_x = gt[0]
    origin_y = gt[3]  # top edge

    # For each grid cell, count valid pixel fraction
    cell_w = float(x_edges[1] - x_edges[0])
    cell_h = float(y_edges[1] - y_edges[0])

    valid_pixels = pixel_valid.sum()
    total_pixels = pixel_valid.size
    print(f"  [NoData] TIFF pixel valid: {valid_pixels}/{total_pixels} "
          f"({100.0*valid_pixels/max(1,total_pixels):.1f}%), "
          f"bands checked: {bands_to_check}")

    # Resample to grid: use block averaging
    # For each grid cell, find the overlapping pixel range
    for r in range(rows):
        y_top = y_edges[r]
        y_bot = y_edges[r + 1]

        # Pixel row indices (image Y goes from top to bottom)
        p_row_top = int(math.floor((origin_y - y_top) / pixel_h))
        p_row_bot = int(math.ceil((origin_y - y_bot) / pixel_h))
        p_row_top = max(0, min(tiff_rows - 1, p_row_top))
        p_row_bot = max(0, min(tiff_rows - 1, p_row_bot))

        if p_row_top > p_row_bot:
            p_row_top, p_row_bot = p_row_bot, p_row_top

        for c in range(cols):
            x_left = x_edges[c]
            x_right = x_edges[c + 1]

            p_col_left = int(math.floor((x_left - origin_x) / pixel_w))
            p_col_right = int(math.ceil((x_right - origin_x) / pixel_w))
            p_col_left = max(0, min(tiff_cols - 1, p_col_left))
            p_col_right = max(0, min(tiff_cols - 1, p_col_right))

            if p_col_left > p_col_right:
                p_col_left, p_col_right = p_col_right, p_col_left

            if p_row_bot >= p_row_top and p_col_right >= p_col_left:
                patch = pixel_valid[p_row_top:p_row_bot+1, p_col_left:p_col_right+1]
                mask[r, c] = float(patch.mean())

    print(f"  [NoData] Grid mask built: {mask.shape[0]}×{mask.shape[1]}, "
          f"mean_valid={mask[mask>0].mean():.3f}")
    return mask


# ======================================================================
# Common grid geometry
# ======================================================================

def make_common_grid(
    points_xy: np.ndarray,
    cell_size: float = 2.0,
    padding_metres: float = 20.0,
) -> Dict:
    """Create a common 2-D grid covering all data sources.

    The grid is defined in **metric** coordinates.

    Returns
    -------
    dict with keys: x_edges, y_edges, rows, cols, cell_size, extent_metres
    """
    x = points_xy[:, 0]
    y = points_xy[:, 1]

    xmin = float(np.min(x)) - padding_metres
    xmax = float(np.max(x)) + padding_metres
    ymin = float(np.min(y)) - padding_metres
    ymax = float(np.max(y)) + padding_metres

    x_range = max(cell_size, xmax - xmin)
    y_range = max(cell_size, ymax - ymin)

    cols = max(2, int(math.ceil(x_range / cell_size)))
    rows = max(2, int(math.ceil(y_range / cell_size)))

    xmax_adj = xmin + cols * cell_size
    ymax_adj = ymin + rows * cell_size

    x_edges = np.linspace(xmin, xmax_adj, cols + 1, dtype=np.float64)
    y_edges = np.linspace(ymin, ymax_adj, rows + 1, dtype=np.float64)

    print(f"  [Grid] {rows}×{cols} cells @ {cell_size:.1f}m, "
          f"extent [{xmin:.0f}, {xmax_adj:.0f}] × [{ymin:.0f}, {ymax_adj:.0f}] m")

    return {
        "x_edges": x_edges,
        "y_edges": y_edges,
        "rows": rows,
        "cols": cols,
        "cell_size": cell_size,
        "extent_metres": (xmin, xmax_adj, ymin, ymax_adj),
    }


# ======================================================================
# Top-level: gather all source data
# ======================================================================

def gather_multi_source_data(
    chunk,
    ortho_tiff_path: Optional[str] = None,
    cell_size: float = 2.0,
    use_dense: bool = True,
    max_points: int = 500_000,
) -> Optional[Dict]:
    """Extract all available data sources for Smart ROI fusion.

    Parameters
    ----------
    chunk : Metashape.Chunk
    ortho_tiff_path : str or None
        Path to the exported multi-band orthomosaic.
    cell_size : float
        Grid cell size in metres.
    use_dense : bool
    max_points : int

    Returns
    -------
    dict with keys:
        grid, pc_density, cam_coverage, nodata_mask,
        center_geo, ref_lat, is_geographic
    Or None if no point data is available.
    """
    print("\n" + "=" * 60)
    print("Smart ROI — Multi-Source Data Gathering")
    print("=" * 60)

    # --- point cloud ---
    pts_xyz = extract_points_xyz(chunk, use_dense=use_dense,
                                 max_points=max_points)
    if pts_xyz is None or len(pts_xyz) < 3:
        print("  Insufficient point data")
        return None

    # --- coordinate conversion ---
    ref_lat = float(np.mean(pts_xyz[:, 1])) if len(pts_xyz) > 0 else 0.0
    is_geographic = abs(ref_lat) > 0.01 and abs(pts_xyz[:, 0]).max() < 360

    if is_geographic:
        center_geo_lon = float(np.mean(pts_xyz[:, 0]))
        center_geo_lat = float(np.mean(pts_xyz[:, 1]))
        dx_deg = pts_xyz[:, 0] - center_geo_lon
        dy_deg = pts_xyz[:, 1] - center_geo_lat
        dx_m, dy_m = _degrees_to_metres(dx_deg, dy_deg, ref_lat)
        pts_metric_xy = np.column_stack([dx_m, dy_m])
        cam_metric_shift = (center_geo_lon, center_geo_lat)
        print(f"  CRS: geographic → metric (centre {center_geo_lon:.6f}°, "
              f"{center_geo_lat:.6f}°)")
    else:
        center_geo_lon, center_geo_lat = 0.0, 0.0
        pts_metric_xy = pts_xyz[:, :2].copy()
        cam_metric_shift = None
        print("  CRS: already metric")

    # --- common grid ---
    grid_info = make_common_grid(pts_metric_xy, cell_size=cell_size)
    x_edges = grid_info["x_edges"]
    y_edges = grid_info["y_edges"]

    # --- Source 1: PC density ---
    pc_density = build_point_cloud_density_grid(pts_metric_xy, x_edges, y_edges)

    # --- Source 2: Camera coverage ---
    geo_shift = (center_geo_lon, center_geo_lat) if is_geographic else None
    cam_coverage = build_camera_coverage_grid(
        chunk, x_edges, y_edges,
        geo_to_metric_shift=geo_shift,
        ref_lat=ref_lat,
    )

    # --- Source 3: NoData mask ---
    nodata_mask = None
    if ortho_tiff_path:
        nodata_mask = build_nodata_mask_from_tiff(ortho_tiff_path,
                                                  x_edges, y_edges)

    print("=" * 60 + "\n")

    return {
        "grid": grid_info,
        "pc_density": pc_density,
        "cam_coverage": cam_coverage,
        "nodata_mask": nodata_mask,
        "center_geo": (center_geo_lon, center_geo_lat),
        "ref_lat": ref_lat,
        "is_geographic": is_geographic,
        "cam_metric_shift": cam_metric_shift,
    }
