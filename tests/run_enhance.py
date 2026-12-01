"""Run low-frequency dodging illumination/color enhancement for GeoTIFF orthomosaics.

Usage:
    python tests/run_enhance.py <input.tif> [output.tif] [options]

If output is omitted, it defaults to <input>_enhanced.tif.
"""
import argparse
import os
import sys
import time


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from aqmi.postprocess.enhance import enhance_orthomosaic
from aqmi.postprocess.workflow import default_enhanced_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run low-frequency dodging illumination/color enhancement"
    )
    parser.add_argument("input", help="input GeoTIFF")
    parser.add_argument(
        "output",
        nargs="?",
        help="output GeoTIFF; default is <input>_enhanced.tif",
    )
    parser.add_argument(
        "--target-percentile",
        type=float,
        default=None,
        help="target luminance percentile; default 60",
    )
    parser.add_argument("--dodge-strength", type=float, default=None)
    parser.add_argument("--gain-min", type=float, default=None)
    parser.add_argument("--gain-max", type=float, default=None)
    parser.add_argument("--green-threshold", type=float, default=None)
    parser.add_argument("--green-compress", type=float, default=None)
    parser.add_argument("--chroma-reduction", type=float, default=None)
    parser.add_argument("--color-gain", type=float, nargs=3, default=None, metavar=("R", "G", "B"))
    parser.add_argument("--reference", default=None)
    parser.add_argument("--reference-strength", type=float, default=None)
    parser.add_argument("--reference-gain-min", type=float, default=None)
    parser.add_argument("--reference-gain-max", type=float, default=None)
    parser.add_argument("--reference-offset-limit", type=float, default=None)
    parser.add_argument("--saturation", type=float, default=None,
                        help="Luminance-preserving saturation factor (default 1.1)")
    parser.add_argument(
        "--build-pyramids",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="为成果构建外置金字塔(.ovr)，加快ArcMap打开 (默认开启)",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    src = args.input
    dst = args.output if args.output else str(default_enhanced_path(src))

    t0 = time.perf_counter()
    ok = enhance_orthomosaic(
        src,
        dst,
        reference_path=args.reference,
        reference_strength=args.reference_strength,
        reference_gain_min=args.reference_gain_min,
        reference_gain_max=args.reference_gain_max,
        reference_offset_limit=args.reference_offset_limit,
        target_percentile=args.target_percentile,
        dodge_strength=args.dodge_strength,
        dodge_gain_min=args.gain_min,
        dodge_gain_max=args.gain_max,
        green_threshold=args.green_threshold,
        green_compress=args.green_compress,
        chroma_reduction=args.chroma_reduction,
        color_gain=tuple(args.color_gain) if args.color_gain else None,
    )
    print(f"增强（匀光匀色）用时: {time.perf_counter() - t0:.1f} 秒")
    print("RESULT:", "OK" if ok else "FAILED", "->", dst)
    if ok and args.build_pyramids:
        from aqmi.utils.raster_preview import build_raster_pyramids

        try:
            build_raster_pyramids(dst)
        except Exception as e:
            print(f"警告: 金字塔构建失败 {dst}: {e}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
