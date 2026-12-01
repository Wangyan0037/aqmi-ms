"""Raster post-processing utilities for AQMI orthomosaic outputs."""

from .enhance import enhance_orthomosaic
from .raster_crop import (
    crop_rasters_aligned,
    crop_raster_in_place,
    fill_background_as_white,
    fill_white_as_nodata,
    flatten_alpha,
)
from .workflow import (
    PostprocessResult,
    default_cropped_path,
    default_enhanced_path,
    default_extract_path,
    postprocess_joint_outputs,
)

__all__ = [
    "PostprocessResult",
    "crop_raster_in_place",
    "crop_rasters_aligned",
    "default_cropped_path",
    "default_enhanced_path",
    "default_extract_path",
    "enhance_orthomosaic",
    "fill_background_as_white",
    "fill_white_as_nodata",
    "flatten_alpha",
    "postprocess_joint_outputs",
]
