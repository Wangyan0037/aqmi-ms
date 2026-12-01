from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from aqmi.postprocess.enhance import enhance_orthomosaic
from aqmi.postprocess.raster_crop import (
    CropWindow,
    Margins,
    crop_rasters_to_aligned,
    fill_background_as_white,
    flatten_alpha,
)


@dataclass(frozen=True)
class PostprocessResult:
    rgb_path: Path
    cropped_path: Optional[Path]
    extract_path: Optional[Path]
    enhanced_path: Optional[Path]
    crop_window: CropWindow
    filled_white_pixels: dict[Path, int]


def default_enhanced_path(rgb_path: str | Path) -> Path:
    path = Path(rgb_path)
    return path.with_name(f"{path.stem}_enhanced{path.suffix}")


def default_extract_path(rgb_path: str | Path) -> Path:
    path = Path(rgb_path)
    return path.with_name(f"{path.stem}_extract{path.suffix}")


def default_cropped_path(path: str | Path) -> Path:
    path = Path(path)
    return path.with_name(f"{path.stem}_cropped{path.suffix}")


def add_enhance_arguments(parser: argparse.ArgumentParser) -> None:
    """注册可选的匀光匀色增强参数（命名与 tests/run_enhance.py 一致，默认 None 走 enhance 默认值）。"""
    parser.add_argument(
        "--target-percentile", type=float, default=None,
        help="Low-frequency dodge target luminance percentile (default 60).",
    )
    parser.add_argument(
        "--dodge-strength", type=float, default=None,
        help="Dodge correction strength 0-1, correction is eased toward no-change (default 0.18).",
    )
    parser.add_argument("--gain-min", type=float, default=None,
                        help="Dodge gain lower clamp (default 0.97 with reference, 0.96 without).")
    parser.add_argument("--gain-max", type=float, default=None,
                        help="Dodge gain upper clamp (default 1.035 with reference, 1.045 without).")
    parser.add_argument("--green-threshold", type=float, default=None,
                        help="Highlight compression start luminance (default 122).")
    parser.add_argument("--green-compress", type=float, default=None,
                        help="Highlight compression slope (default 0.65 with reference, 0.70 without).")
    parser.add_argument("--chroma-reduction", type=float, default=None,
                        help="Saturation reduction strength for vivid pixels (default 0.16 with reference, 0.10 without).")
    parser.add_argument("--color-gain", type=float, nargs=3, metavar=("R", "G", "B"), default=None,
                        help="Per-channel RGB style gain (default 1.020 1.025 0.985 with reference, 1.020 1.045 0.985 without).")
    parser.add_argument("--saturation", type=float, default=None,
                        help="Luminance-preserving saturation factor (default 1.1); 1.0 neutral, >1 boosts (no upper cap, vivid pixels eased), <1 desaturates.")
    parser.add_argument("--reference", default=None,
                        help="Reference RGB TIFF for weak color matching; switches all defaults to reference mode.")
    parser.add_argument("--reference-strength", type=float, default=None,
                        help="Reference color-matching strength 0-1 (default 0.16 with reference, 0.30 without).")
    parser.add_argument("--reference-gain-min", type=float, default=None,
                        help="Reference match gain lower clamp (default 0.97 with reference, 0.92 without).")
    parser.add_argument("--reference-gain-max", type=float, default=None,
                        help="Reference match gain upper clamp (default 1.035 with reference, 1.08 without).")
    parser.add_argument("--reference-offset-limit", type=float, default=None,
                        help="Reference match offset limit in gray levels (default 3 with reference, 8 without).")


# (argparse dest, enhance_orthomosaic 形参名)
_ENHANCE_ARG_DESTS = (
    ("target_percentile", "target_percentile"),
    ("dodge_strength", "dodge_strength"),
    ("gain_min", "dodge_gain_min"),
    ("gain_max", "dodge_gain_max"),
    ("green_threshold", "green_threshold"),
    ("green_compress", "green_compress"),
    ("chroma_reduction", "chroma_reduction"),
    ("saturation", "saturation"),
    ("reference", "reference_path"),
    ("reference_strength", "reference_strength"),
    ("reference_gain_min", "reference_gain_min"),
    ("reference_gain_max", "reference_gain_max"),
    ("reference_offset_limit", "reference_offset_limit"),
)


def build_enhance_options(args: argparse.Namespace) -> dict:
    """收集显式传入的增强参数；未传的保持 enhance_orthomosaic 默认行为。"""
    options: dict = {}
    for arg_dest, kwarg in _ENHANCE_ARG_DESTS:
        value = getattr(args, arg_dest, None)
        if value is not None and value != "":
            options[kwarg] = value
    color_gain = getattr(args, "color_gain", None)
    if color_gain is not None:
        options["color_gain"] = tuple(float(v) for v in color_gain)
    return options


def postprocess_joint_outputs(
    rgb_path: str | Path,
    extract_path: str | Path | None = None,
    enhanced_path: str | Path | None = None,
    cropped_path: str | Path | None = None,
    crop_margins: Margins = (800, 800, 1200, 1200),
    enhance_options: Optional[dict] = None,
    build_pyramids: bool = True,
    run_enhance: bool = True,
) -> PostprocessResult:
    # GDAL 4.0 起异常将默认开启; 显式开启同时消除 FutureWarning。
    # raster_crop/enhance 的失败分支本就抛 RuntimeError, 行为等价。
    from osgeo import gdal
    gdal.UseExceptions()

    rgb_path = Path(rgb_path)
    extract_path = Path(extract_path) if extract_path is not None else default_extract_path(rgb_path)
    enhanced_path = Path(enhanced_path) if enhanced_path is not None else default_enhanced_path(rgb_path)
    cropped_target = Path(cropped_path) if cropped_path is not None else default_cropped_path(rgb_path)

    if not rgb_path.is_file():
        raise FileNotFoundError(f"RGB TIFF does not exist: {rgb_path}")

    enhanced_path.parent.mkdir(parents=True, exist_ok=True)
    cropped_target.parent.mkdir(parents=True, exist_ok=True)

    # Only RGB gets a separate *_cropped.tif; extract stays as the Metashape original.
    # Drop any stale extract_cropped from older runs.
    stale_extract_cropped = default_cropped_path(extract_path)
    if stale_extract_cropped.is_file():
        try:
            stale_extract_cropped.unlink()
        except OSError:
            pass

    crop_window, crop_applied = crop_rasters_to_aligned(
        rgb_path,
        cropped_target,
        secondary=(),
        margins=crop_margins,
    )
    print(f"原图保留: {rgb_path}")
    print(f"Crop window: {crop_window}")
    if crop_applied:
        print(f"裁剪输出: {cropped_target}")
        work_rgb = cropped_target
        out_cropped = cropped_target
    else:
        print("跳过裁剪（不规则测区/无需裁切），不输出 *_cropped.tif")
        work_rgb = rgb_path
        out_cropped = None

    # Fill white on the enhance source; also on extract if present (no separate extract crop).
    t_fill = time.perf_counter()
    filled = {work_rgb: fill_background_as_white(work_rgb)}
    if extract_path.is_file():
        filled[extract_path] = fill_background_as_white(extract_path)
    print(f"背景填白+边缘平滑用时: {time.perf_counter() - t_fill:.1f} 秒, 填充像素: "
          f"{ {str(p): n for p, n in filled.items()} }")

    t0 = time.perf_counter()
    if run_enhance:
        ok = enhance_orthomosaic(str(work_rgb), str(enhanced_path), crop_inset=0,
                                 crop_nodata_border=False,
                                 **(enhance_options or {}))
        enhance_seconds = time.perf_counter() - t0
        if not ok:
            raise RuntimeError(f"Enhancement failed: {work_rgb}")
        print(f"增强（匀光匀色）用时: {enhance_seconds:.1f} 秒")
        if not enhanced_path.is_file():
            raise RuntimeError(f"Enhanced TIFF was not created: {enhanced_path}")
    else:
        enhanced_path = None
        print("跳过匀光匀色 (--no-enhance)")

    # 白底交付物把 alpha 置为不透明：否则 GDAL 建金字塔时对透明区做预乘，
    # 金字塔里 RGB 变 (0,0,0)，忽略 alpha 的查看器会显示四周黑边
    t_flat = time.perf_counter()
    flattened = {}
    for p in (work_rgb, enhanced_path):
        if p is not None and p.is_file():
            flattened[p] = flatten_alpha(p)
    if extract_path.is_file():
        flattened[extract_path] = flatten_alpha(extract_path)
    print(f"alpha 置不透明用时: {time.perf_counter() - t_flat:.1f} 秒, 改写像素: "
          f"{ {str(p): n for p, n in flattened.items()} }")

    # 项目输出的 tif 统一构建外置金字塔，供 GIS 软件快速打开
    # （.ovr 新鲜时 build_raster_pyramids 自动跳过）
    if build_pyramids:
        from aqmi.utils.raster_preview import build_raster_pyramids

        for tif_path in (rgb_path, out_cropped, enhanced_path, extract_path):
            if tif_path is None or not tif_path.is_file():
                continue
            try:
                build_raster_pyramids(tif_path)
            except Exception as e:
                print(f"警告: 金字塔构建失败 {tif_path}: {e}")

    return PostprocessResult(
        rgb_path=rgb_path,
        cropped_path=out_cropped,
        extract_path=extract_path if extract_path.is_file() else None,
        enhanced_path=enhanced_path,
        crop_window=crop_window,
        filled_white_pixels=filled,
    )
