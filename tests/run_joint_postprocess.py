"""Run Metashape joint, then crop all output rasters and enhance rgb.tif."""
import argparse
import sys
from pathlib import Path


def ensure_project_root_on_path():
    script_path = Path(__file__).resolve()
    project_root = script_path.parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    return project_root


PROJECT_ROOT = ensure_project_root_on_path()

from aqmi.joint.run_pipeline_runner import process as run_joint_pipeline
from aqmi.postprocess.workflow import (
    add_enhance_arguments,
    build_enhance_options,
    default_enhanced_path,
    default_extract_path,
    postprocess_joint_outputs,
)
from aqmi.utils.timing import StageTimer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Metashape joint pipeline and post-process outputs")
    parser.add_argument("--input", required=True, help="Input photo folder")
    parser.add_argument("--output", required=True, help="Output RGB GeoTIFF path")
    parser.add_argument("--enhanced-output", help="Enhanced GeoTIFF path; default is OUTPUT with _enhanced suffix")
    parser.add_argument("--metashape-path", help="metashape.exe path; falls back to AQMI config.toml")
    parser.add_argument("--timeout", type=int, default=240 * 60 * 60,
                        help="Metashape timeout seconds; 0 for unlimited (default 240h)")
    parser.add_argument(
        "--crop-margins",
        type=int,
        nargs=4,
        metavar=("TOP", "BOTTOM", "LEFT", "RIGHT"),
        default=(800, 800, 1200, 1200),
        help="Extra crop pixels after NoData trimming. Default: 800 800 1200 1200.",
    )
    parser.add_argument(
        "--build-pyramids",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="为增强成果构建外置金字塔(.ovr)，加快ArcMap打开 (默认开启)",
    )
    parser.add_argument(
        "--resume-project",
        help="断点恢复: 已保存的 .psx 工程路径; 自动检测已完成阶段并逐级跳过",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="断点恢复(自动发现): 在输出目录自动查找 08_orthomosaic_final.psx / "
             "06_point_cloud.psx 并恢复; 显式 --resume-project 优先",
    )
    parser.add_argument(
        "--extract-output",
        help="提取影像输出路径; 缺省不生成提取影像",
    )
    parser.add_argument(
        "--match-downscale",
        type=int,
        default=None,
        help="照片匹配分辨率档位; 缺省1(GUI默认High)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="不过滤Metashape内部逐相机日志(默认过滤刷屏行, 全量仍写入日志文件)",
    )
    parser.add_argument(
        "--depth-downscale",
        type=int,
        default=None,
        help="深度图分辨率档位; 缺省4(GUI默认Medium)",
    )
    parser.add_argument(
        "--ortho-max-resolution",
        type=float,
        default=None,
        help="正射影像分辨率上限(米/像素); 缺省原生分辨率, 0同原生",
    )
    parser.add_argument(
        "--dem-max-resolution",
        type=float,
        default=None,
        help="DEM分辨率上限(米/像素); 缺省Metashape默认, 0同默认",
    )
    parser.add_argument(
        "--refine-seamlines",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="拼接线优化(可见光默认开启); 大测区内存紧张时用 --no-refine-seamlines 关闭",
    )
    parser.add_argument(
        "--epsg",
        default=None,
        help="导出重投影: 缺省不投影(WGS84经纬度); cgcs2000=自动选CGCS2000三度带; wgs84/utm=自动选WGS84 UTM带; 数字=显式EPSG",
    )
    parser.add_argument(
        "--skip-postprocess",
        action="store_true",
        help="只要正射: 跳过裁剪/匀光等后处理, 不产出 *_cropped/*_enhanced",
    )
    parser.add_argument(
        "--no-enhance",
        action="store_true",
        help="跳过匀光匀色, 仍产出裁剪图(填白+alpha处理); 与 --enhanced-output 互斥",
    )
    parser.add_argument(
        "--resample",
        type=float,
        default=None,
        help="正射完成后自动重采样到指定分辨率(米/像素), 保留原生正射的同时"
             "输出 <名>_<厘米数>cm.tif, 如 --resample 0.1 → rgb_10cm.tif",
    )
    parser.add_argument(
        "--resample-source",
        choices=["auto", "ortho", "cropped"],
        default="auto",
        help="重采样输入: auto=有裁剪图用裁剪图, 否则原始正射(默认); "
             "ortho=强制原始正射; cropped=强制裁剪图(无裁剪图时报错)",
    )
    parser.add_argument(
        "--resample-output",
        default=None,
        help="重采样输出路径; 缺省 <输入名>_<厘米数>cm.tif",
    )
    add_enhance_arguments(parser)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    overall = StageTimer("可见光全流程(正射+后处理)")
    input_dir = Path(args.input)
    output_path = Path(args.output)
    enhanced_path = Path(args.enhanced_output) if args.enhanced_output else default_enhanced_path(output_path)
    extract_path = Path(args.extract_output) if args.extract_output else None

    if not input_dir.is_dir():
        raise SystemExit(f"Input folder does not exist: {input_dir}")
    if output_path.suffix.lower() not in {".tif", ".tiff"}:
        raise SystemExit("--output must be a .tif or .tiff file path")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    enhanced_path.parent.mkdir(parents=True, exist_ok=True)

    if args.resume and not args.resume_project:
        # 自动发现输出目录里的工程(08 成品工程优先, 06 点云中间工程其次)
        candidates = [output_path.parent / "08_orthomosaic_final.psx",
                      output_path.parent / "06_point_cloud.psx"]
        found = next((c for c in candidates if c.is_file()), None)
        if found:
            args.resume_project = str(found)
            print(f"断点恢复: 自动检测到工程 {args.resume_project}")
        else:
            print("断点恢复 (--resume): 输出目录未找到可恢复的工程文件, 全新执行")
    if args.resume_project and not Path(args.resume_project).is_file():
        raise SystemExit(f"恢复工程不存在: {args.resume_project}")

    enhance_options = build_enhance_options(args)

    print("AQMI project root:", PROJECT_ROOT)
    print("Input photos:", input_dir)
    print("Output TIFF:", output_path)
    print("Extract TIFF:", extract_path if extract_path else "(未指定，不生成)")
    print("Enhanced TIFF:", enhanced_path)
    if enhance_options:
        print("Enhance options:", enhance_options)
    else:
        print("Enhance options: (defaults)")

    print("\n" + "=" * 60)
    print("PHASE 1: 正射处理管线")
    print("=" * 60)
    overall.start("PHASE 1: 正射处理管线")
    success = run_joint_pipeline(
        str(input_dir),
        str(output_path),
        timeout=args.timeout,
        metashape_path=args.metashape_path,
        resume_project=args.resume_project,
        extract_path=str(extract_path) if extract_path else None,
        match_downscale=args.match_downscale,
        depth_downscale=args.depth_downscale,
        dem_max_resolution=args.dem_max_resolution,
        ortho_max_resolution=args.ortho_max_resolution,
        refine_seamlines=args.refine_seamlines,
        export_epsg=args.epsg,
        verbose=args.verbose,
    )
    if not success:
        overall.summary()
        raise SystemExit("Metashape joint pipeline failed")
    if not output_path.is_file():
        overall.summary()
        raise SystemExit(f"Joint output TIFF was not created: {output_path}")

    def _run_resample_step(input_path):
        """对指定输入(裁剪图或原始正射)自动重采样一份(两条路径共用)。"""
        res = float(args.resample)
        if res <= 0:
            raise SystemExit("--resample must be a positive resolution in metres")
        input_path = Path(input_path)
        if args.resample_output:
            rs_out = Path(args.resample_output)
        else:
            cm = int(round(res * 100))
            rs_out = input_path.with_name(f"{input_path.stem}_{cm}cm{input_path.suffix or '.tif'}")
        if rs_out.resolve() == input_path.resolve():
            raise SystemExit("--resample-output must differ from resample input")
        rs_out.parent.mkdir(parents=True, exist_ok=True)
        overall.start("PHASE 3: 重采样")
        from run_resample import resample_raster  # tests 目录在脚本 sys.path 上
        src_info, out_info, notes = resample_raster(
            str(input_path), str(rs_out), resolution=res,
            build_pyramids=args.build_pyramids)
        for note in notes:
            print(f"  · {note}")
        sw, sh = src_info["size"]
        ow, oh = out_info["size"]
        sx, sy = src_info["res"]
        ox, oy = out_info["res"]
        print(f"[OK] 重采样完成: {rs_out}")
        print(f"  {sw}x{sh} ({sx:.6g}) → {ow}x{oh} ({ox:.6g}) | "
              f"波段 {out_info['bands']} | EPSG:{out_info['crs']}")
        return rs_out

    def _resolve_resample_input(cropped_path):
        """按 --resample-source 决定重采样输入。"""
        if args.resample_source == "ortho":
            return output_path
        if args.resample_source == "cropped":
            if not cropped_path:
                raise SystemExit("--resample-source cropped: 本次未产出裁剪图"
                                 "(裁剪被跳过或测区不规则), 改用 auto/ortho")
            return Path(cropped_path)
        # auto: 优先裁剪图
        if cropped_path:
            print("重采样输入: 裁剪图 (auto)")
            return Path(cropped_path)
        print("重采样输入: 原始正射 (auto, 本次无裁剪图)")
        return output_path

    if args.skip_postprocess:
        # 只要正射: 跳过裁剪/匀光; 仍按需为正射建金字塔方便 GIS 打开
        if args.build_pyramids:
            from aqmi.utils.raster_preview import build_raster_pyramids
            try:
                build_raster_pyramids(output_path)
            except Exception as e:
                print(f"警告: 金字塔构建失败 {output_path}: {e}")
        print("\n跳过后处理 (--skip-postprocess), 最终输出:")
        print("RGB TIFF (正射):", output_path)
        if args.resample is not None:
            if args.resample_source == "cropped":
                raise SystemExit("--skip-postprocess 与 --resample-source cropped 冲突: "
                                 "跳过后处理时不产出裁剪图")
            rs_out = _run_resample_step(_resolve_resample_input(None))
            print("Resampled TIFF:", rs_out)
        overall.summary()
        return 0

    print("\n" + "=" * 60)
    print("PHASE 2: 裁剪+匀光匀色")
    print("=" * 60)
    overall.start("PHASE 2: 裁剪+匀光匀色")
    result = postprocess_joint_outputs(
        output_path,
        extract_path=extract_path,
        enhanced_path=enhanced_path,
        crop_margins=tuple(args.crop_margins),
        enhance_options=enhance_options,
        build_pyramids=args.build_pyramids,
        run_enhance=not args.no_enhance,
    )

    print("Postprocess complete")
    print("RGB TIFF (原图):", result.rgb_path)
    print("Cropped TIFF:", result.cropped_path or "skipped")
    print("Extract TIFF:", result.extract_path or "not found")
    print("Enhanced TIFF:", result.enhanced_path or "skipped (--no-enhance)")
    print("Crop window:", result.crop_window)
    if args.resample is not None:
        rs_out = _run_resample_step(_resolve_resample_input(result.cropped_path))
        print("Resampled TIFF:", rs_out)
    overall.summary()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
