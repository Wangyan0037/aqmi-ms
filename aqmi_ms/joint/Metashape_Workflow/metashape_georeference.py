import math
import os

import Metashape

from aqmi_ms.constant import DOM_TARGET_RESOLUTION, DOM_TARGET_RESOLUTION_TOLERANCE
from aqmi_ms.utils.gdal import warp_raster, validate_raster_resolution


CGCS2000_3DEG_CM_EPSG_START = 4534
CGCS2000_3DEG_CM_MIN_LONGITUDE = 75
CGCS2000_3DEG_CM_MAX_LONGITUDE = 135


def _get_camera_reference_locations(chunk):
    locations = []
    for camera in chunk.cameras:
        reference = getattr(camera, "reference", None)
        location = getattr(reference, "location", None)
        if location is not None:
            locations.append(location)
    return locations


def _get_center_longitude(chunk):
    locations = _get_camera_reference_locations(chunk)
    if not locations:
        return None

    source_crs = (
        getattr(chunk, "camera_crs", None)
        or getattr(chunk, "crs", None)
        or Metashape.CoordinateSystem("EPSG::4326")
    )
    wgs84_crs = Metashape.CoordinateSystem("EPSG::4326")
    longitudes = []

    for location in locations:
        try:
            wgs84_location = Metashape.CoordinateSystem.transform(location, source_crs, wgs84_crs)
            lon = float(wgs84_location.x)
            if -180 <= lon <= 180:
                longitudes.append(lon)
        except Exception:
            continue

    if not longitudes:
        return None

    return sum(longitudes) / len(longitudes)


def get_cgcs2000_3deg_cm_epsg(center_longitude):
    central_meridian = int(math.floor(center_longitude / 3.0 + 0.5) * 3)
    central_meridian = max(
        CGCS2000_3DEG_CM_MIN_LONGITUDE,
        min(CGCS2000_3DEG_CM_MAX_LONGITUDE, central_meridian),
    )
    epsg = CGCS2000_3DEG_CM_EPSG_START + (central_meridian - CGCS2000_3DEG_CM_MIN_LONGITUDE) // 3
    return epsg, central_meridian


def get_chunk_cgcs2000_3deg_info(chunk):
    center_longitude = _get_center_longitude(chunk)
    if center_longitude is None or not math.isfinite(center_longitude):
        return None

    epsg, central_meridian = get_cgcs2000_3deg_cm_epsg(center_longitude)
    return {
        "epsg": epsg,
        "central_meridian": central_meridian,
        "center_longitude": center_longitude,
    }


def get_metashape_orthomosaic_path(output_path):
    base, ext = os.path.splitext(output_path)
    return f"{base}_metashape_wgs84{ext or '.tif'}"


def get_native_orthomosaic_path(output_path):
    base, ext = os.path.splitext(output_path)
    return f"{base}_raw{ext or '.tif'}"


def get_extract_orthomosaic_path(output_path):
    base, ext = os.path.splitext(output_path)
    return f"{base}_extract{ext or '.tif'}"


def reproject_orthomosaic_with_gdal(
    input_path,
    output_path,
    target_epsg,
    source_epsg=4326,
    target_resolution=None,
    resample_alg="bilinear",
):
    return warp_raster(
        input_path,
        output_path,
        source_epsg,
        target_epsg,
        target_resolution=target_resolution,
        resample_alg=resample_alg,
    )


def build_extract_orthomosaic_with_gdal(input_path, output_path, target_epsg, source_epsg=4326):
    result = reproject_orthomosaic_with_gdal(
        input_path,
        output_path,
        target_epsg,
        source_epsg=source_epsg,
        target_resolution=DOM_TARGET_RESOLUTION,
        resample_alg="bilinear",
    )
    resolution_info = validate_raster_resolution(
        output_path,
        DOM_TARGET_RESOLUTION,
        tolerance=DOM_TARGET_RESOLUTION_TOLERANCE,
    )
    result["resolution"] = resolution_info["resolution"]
    result["x_resolution"] = resolution_info["x_resolution"]
    result["y_resolution"] = resolution_info["y_resolution"]
    return result
