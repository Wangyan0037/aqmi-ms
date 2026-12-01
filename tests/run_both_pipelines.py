"""Run visible-light and multispectral pipelines sequentially on one dataset.

The two Metashape pipelines run one after another (never concurrently) to
avoid memory contention on a single machine. Visible-light runs first.

Usage::

    uv run python tests/run_both_pipelines.py \
        --input "F:\\Project\\20260915\\DJI_xxx" \
        --output-dir "G:\\无人机数据\\20260915\\DJI_xxx"
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
# 项目未 pip 安装(无 [build-system]), 以脚本方式运行时需手动把仓库根
# 放入 sys.path, run_step 里的 `from aqmi...` import 才能解析
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

VISIBLE_RUNNER = PROJECT_ROOT / "tests" / "run_joint_postprocess.py"
MULTISPECTRAL_RUNNER = PROJECT_ROOT / "tests" / "run_multispectral_full.py"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run visible + multispectral pipelines sequentially"
    )
    parser.add_argument("--input", required=True, help="Input photo folder")
    parser.add_argument("--output-dir", required=True,
                        help="Output directory; rgb.tif / ms.tif / ms_cropped.tif go here")
    parser.add_argument("--skip-visible", action="store_true",
                        help="Skip the visible-light pipeline")
    parser.add_argument("--skip-multispectral", action="store_true",
                        help="Skip the multispectral pipeline")
    parser.add_argument("--continue-on-error", action="store_true",
                        help="Run the second pipeline even if the first fails")
    parser.add_argument("--build-pyramids", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="为最终产物构建外置金字塔(.ovr) (默认开启)")
    parser.add_argument("--resume", action="store_true",
                        help="断点恢复: 自动检测输出目录中的工程文件，"
                             "逐级跳过已完成阶段")
    parser.add_argument("--verbose", action="store_true",
                        help="不过滤Metashape内部逐相机日志(默认过滤刷屏行)")
    parser.add_argument("--match-downscale", type=int, default=None,
                        help="可见光照片匹配分辨率档位; 缺省1(GUI默认High)")
    parser.add_argument("--depth-downscale", type=int, default=None,
                        help="可见光深度图分辨率档位; 缺省4(GUI默认Medium)")
    parser.add_argument("--ortho-max-resolution", type=float, default=None,
                        help="可见光正射影像分辨率上限(米/像素); 缺省原生, 0同原生")
    parser.add_argument("--dem-max-resolution", type=float, default=None,
                        help="可见光DEM分辨率上限(米/像素); 缺省Metashape默认, 0同默认")
    parser.add_argument("--refine-seamlines", action=argparse.BooleanOptionalAction,
                        default=None,
                        help="拼接线优化透传: 可见光默认开启(大测区可用 "
                             "--no-refine-seamlines 关), 多光谱默认关闭"
                             "(multiplane 开启实测报 Empty orthomosaic)")
    parser.add_argument("--epsg", default=None,
                        help="重投影透传两条管线: cgcs2000=自动CGCS2000三度带; wgs84/utm=自动WGS84 UTM; 数字=显式EPSG; 缺省不投影")
    parser.add_argument("--metashape-path",
                        default=None,
                        help="Path to metashape.exe; 缺省回退环境变量 "
                             "AQMI_METASHAPE_SOFTWARE_PATH / METASHAPE_SOFTWARE_PATH, "
                             "再回退 config.toml")
    parser.add_argument("--timeout", type=int, default=0,
                        help="Per-pipeline timeout in seconds; 0 means unlimited")
    return parser


def run_step(name, command, timeout, verbose=False):
    print()
    print("=" * 60)
    print(f"[{name}] 开始")
    print("=" * 60)
    print("命令:", subprocess.list2cmdline(command))
    print(flush=True)

    from aqmi.utils.metashape_output import run_metashape_filtered

    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"run_both_{name}.log"
    print(f"完整日志: {log_path}", flush=True)

    start = time.perf_counter()
    try:
        returncode, _ = run_metashape_filtered(
            command,
            cwd=str(PROJECT_ROOT),
            timeout=timeout if timeout > 0 else None,
            log_path=str(log_path),
            verbose=verbose,
        )
    except subprocess.TimeoutExpired:
        returncode = -1
        print(f"[{name}] 超时 ({timeout} 秒)，强制终止")
    elapsed = time.perf_counter() - start

    status = "成功" if returncode == 0 else f"失败 (exit {returncode})"
    print(f"\n[{name}] {status}，耗时 {elapsed / 60:.1f} 分钟")
    return returncode == 0


def describe_output(path):
    path = Path(path)
    if path.is_file():
        return f"{path.name}  ({path.stat().st_size / (1024 ** 3):.2f} GB)"
    return f"{path.name}  (未生成)"


def main() -> int:
    args = build_parser().parse_args()

    input_dir = Path(args.input)
    output_dir = Path(args.output_dir)
    if not input_dir.is_dir():
        raise SystemExit(f"输入目录不存在: {input_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    rgb_output = output_dir / "rgb.tif"
    ms_output = output_dir / "ms.tif"
    ms_cropped_output = output_dir / "ms_cropped.tif"

    python = sys.executable
    steps = []
    # 多光谱链路的统一回退(CLI > 环境变量 > config.toml); 可见光子脚本自身也有回退
    from run_multispectral_full import resolve_metashape_path

    metashape_path = resolve_metashape_path(args.metashape_path)
    print("Metashape:", metashape_path)
    if not args.skip_visible:
        visible_command = [
            python, str(VISIBLE_RUNNER),
            "--input", str(input_dir),
            "--output", str(rgb_output),
            "--metashape-path", str(metashape_path),
            "--timeout", str(args.timeout),
        ]
        if args.verbose:
            visible_command.append("--verbose")
        if args.build_pyramids:
            visible_command.append("--build-pyramids")
        else:
            visible_command.append("--no-build-pyramids")
        if args.resume:
            visible_resume = None
            for name in ("08_orthomosaic_final.psx", "06_point_cloud.psx"):
                candidate = output_dir / name
                if candidate.is_file():
                    visible_resume = str(candidate)
                    break
            if visible_resume:
                visible_command.extend(["--resume-project", visible_resume])
                print(f"[可见光] 断点恢复工程: {visible_resume}")
        if args.match_downscale is not None:
            visible_command.extend(["--match-downscale", str(args.match_downscale)])
        if args.depth_downscale is not None:
            visible_command.extend(["--depth-downscale", str(args.depth_downscale)])
        if args.ortho_max_resolution is not None:
            visible_command.extend(["--ortho-max-resolution", str(args.ortho_max_resolution)])
        if args.dem_max_resolution is not None:
            visible_command.extend(["--dem-max-resolution", str(args.dem_max_resolution)])
        if args.refine_seamlines is True:
            visible_command.append("--refine-seamlines")
        elif args.refine_seamlines is False:
            visible_command.append("--no-refine-seamlines")
        if args.epsg:
            visible_command.extend(["--epsg", str(args.epsg)])
        steps.append(("可见光(正射+裁剪+匀光)", visible_command))
    if not args.skip_multispectral:
        ms_command = [
            python, str(MULTISPECTRAL_RUNNER),
            "--input", str(input_dir),
            "--output", str(ms_output),
            "--cropped-output", str(ms_cropped_output),
            "--metashape-path", str(metashape_path),
            "--timeout", str(args.timeout),
        ]
        if args.verbose:
            ms_command.append("--verbose")
        if args.build_pyramids:
            ms_command.append("--build-pyramids")
        else:
            ms_command.append("--no-build-pyramids")
        if args.resume:
            ms_resume = output_dir / "multispectral_project.psx"
            if ms_resume.is_file():
                ms_command.extend(["--resume-project", str(ms_resume)])
                print(f"[多光谱] 断点恢复工程: {ms_resume}")
        if args.refine_seamlines is True:
            # 不对称转发: 多光谱默认已关, --no-refine-seamlines 不必透传(冗余);
            # 仅显式 --refine-seamlines 时透传强开(multiplane 有 Empty orthomosaic 风险)
            ms_command.append("--refine-seamlines")
        if args.epsg:
            ms_command.extend(["--epsg", str(args.epsg)])
        steps.append(("多光谱(反射率+NDVI+裁剪)", ms_command))
    if args.resume and not steps:
        print("未在输出目录找到可恢复的工程文件，将从头执行")

    if not steps:
        raise SystemExit("可见光与多光谱均被跳过，没有可执行的任务")

    print(f"输入: {input_dir}")
    print(f"输出目录: {output_dir}")
    print(f"执行顺序: {' -> '.join(name for name, _ in steps)} (串行，不同时运行)")

    results = {}
    overall_start = time.perf_counter()
    for name, command in steps:
        results[name] = run_step(name, command, args.timeout, verbose=args.verbose)
        if not results[name] and not args.continue_on_error:
            print(f"\n[{name}] 失败，停止后续步骤 (可用 --continue-on-error 跳过失败继续)")
            break

    total_minutes = (time.perf_counter() - overall_start) / 60
    print()
    print("=" * 60)
    print("总执行汇总")
    print("=" * 60)
    for name, ok in results.items():
        print(f"  {'✓' if ok else '✗'} {name}")
    print(f"  总耗时: {total_minutes:.1f} 分钟")
    print()
    print("产物清单:")
    for path in (rgb_output,
                 output_dir / "rgb_cropped.tif",
                 output_dir / "rgb_enhanced.tif",
                 ms_output,
                 ms_cropped_output,
                 output_dir / "ms_ndvi.tif"):
        print(f"  {describe_output(path)}")

    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
