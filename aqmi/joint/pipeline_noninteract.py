#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
非交互式Metashape完整流程自动化
从照片导入到正射影像生成的完整自动化流程
"""

import Metashape
import os
import sys
import time

# 确保当 Metashape 通过 `-r` 直接运行此文件时，包导入功能正常。
def ensure_project_root_on_path():
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    return project_root


ensure_project_root_on_path()

from aqmi.utils.common import copy_file
from aqmi.utils.timing import StageTimer, format_duration as _format_duration

DEFAULT_METASHAPE_LANGUAGE = "zh_CN"

# 导入所需模块（所有模块都在Metashape_Workflow子文件夹中）
from Metashape_Workflow.import_photos import import_photos, apply_camera_accuracy
from Metashape_Workflow.match_photos import match_photos
from Metashape_Workflow.align_cameras import align_cameras
from Metashape_Workflow.optimize_cameras import optimize_cameras
from Metashape_Workflow.build_depth_maps import build_depth_maps
from Metashape_Workflow.build_point_cloud import build_point_cloud
from Metashape_Workflow.build_dem import build_dem
from Metashape_Workflow.build_orthomosaic import build_orthomosaic
from Metashape_Workflow.export_orthomosaic import export_orthomosaic, resolve_export_projection


def get_native_orthomosaic_path(output_path):
    """生成原始无人机坐标系的正射影像输出路径。"""
    base, ext = os.path.splitext(output_path)
    return f"{base}{ext or '.tif'}"


def get_extract_orthomosaic_path(output_path):
    """生成提取影像输出路径（{base}_extract.tif）。"""
    base, ext = os.path.splitext(output_path)
    return f"{base}_extract{ext or '.tif'}"


def build_extract_outputs_without_projection(native_export_path, extract_export_path):
    # 不做坐标转换时，extract 直接复制原始影像即可，无需 gdalwarp 重采样
    # （否则 gdalwarp -tr 0.3 在地理坐标系下会被解释为 0.3 度而非 0.3 米）
    try:
        if os.path.abspath(native_export_path) != os.path.abspath(extract_export_path):
            copy_file(native_export_path, extract_export_path, ensure_parent=True)
        print(f"提取影像生成完成: {extract_export_path}")
        return True
    except Exception as e:
        print(f"提取影像生成失败: {e}")
        return False


def resolve_report_project_name_fallback(report_project_name, export_path, photos_folder):
    candidates = [
        report_project_name,
        os.path.splitext(os.path.basename(export_path or ""))[0],
        os.path.basename(photos_folder or ""),
    ]

    for candidate in candidates:
        if candidate:
            candidate_text = str(candidate).strip()
            if candidate_text:
                return candidate_text

    return os.path.splitext(os.path.basename(export_path or ""))[0] or os.path.basename(photos_folder or "")


def save_project_rebind_chunk(doc, chunk, project_path):
    """保存工程并返回重新绑定的 chunk 引用.

    Metashape 的 doc.save() 落盘后会在内部重新加载文档（控制台可见
    SaveProject 后紧跟 LoadProject），此前持有的 chunk 引用从此指向
    孤立的内存副本：后续处理结果只存在于副本中，永远不会写入工程，
    再次 save 也因真文档无变更而变成 0 秒空保存。因此每次保存后必须
    重新从 doc 获取 chunk。
    """
    doc.save(project_path)
    for candidate in doc.chunks:
        if chunk.key and candidate.key == chunk.key:
            return candidate
    if len(doc.chunks) == 1:
        return doc.chunks[0]
    for candidate in doc.chunks:
        if candidate.label == chunk.label:
            return candidate
    raise RuntimeError(
        f"保存后无法重新定位 chunk (key={chunk.key}, label={chunk.label!r})")


def configure_metashape_language(language=DEFAULT_METASHAPE_LANGUAGE):
    if not language:
        print("Metashape语言: 保留当前设置")
        return True

    try:
        settings = Metashape.app.settings
        current_language = getattr(settings, "language", "")

        if current_language == language:
            print(f"Metashape语言: {language}")
            return True

        settings.language = language
        settings.save()
        print(f"Metashape语言已设置: {language}")
        return True
    except Exception as e:
        print(f"Metashape语言设置失败，继续执行当前流程: {e}")
        return False


def _detect_completed_stages(chunk):
    """检测工程中已完成的处理阶段，供断点恢复逐级跳过."""

    def _has_tie_points(target):
        tie_points = getattr(target, "tie_points", None)
        try:
            return tie_points is not None and len(tie_points.points) > 0
        except Exception:
            return False

    # 注意: 大点云 len(points) 可能触发惰性加载失败(上方 _has_tie_points 已按
    # try/except 兜底); 汇总打印处的遍历同样有兜底, 两者口径一致
    return {
        "photos": bool(chunk.cameras) and len(chunk.cameras) > 0,
        "tie_points": _has_tie_points(chunk),
        "aligned": any(camera.transform for camera in chunk.cameras),
        "depth_maps": bool(getattr(chunk, "depth_maps", None)),
        "point_cloud": bool(getattr(chunk, "point_cloud", None)),
        "dem": bool(getattr(chunk, "elevation", None)),
        "ortho": bool(getattr(chunk, "orthomosaic", None)),
    }


def _format_size(path):
    size = os.path.getsize(path)
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.2f} GB"
    if size >= 1024 ** 2:
        return f"{size / 1024 ** 2:.1f} MB"
    return f"{size / 1024:.0f} KB"


def _print_run_summary(chunk, products=(), bands=None, extra=()):
    """统一成果摘要: 产物清单+大小、GSD、坐标系、波段、对齐率、连接点、重投影误差."""
    print("\n" + "=" * 60)
    print("成果清单")
    print("=" * 60)
    for path in products:
        if path and os.path.isfile(path):
            print(f"  产物: {path} ({_format_size(path)})")
    try:
        gsd = getattr(chunk.orthomosaic, "resolution", None) if chunk.orthomosaic else None
        if gsd:
            print(f"  GSD: {float(gsd):.4f} m/pix")
    except Exception:
        pass
    try:
        if chunk.crs:
            print(f"  坐标系: {chunk.crs.name}")
    except Exception:
        pass
    if bands:
        print(f"  波段: {bands}")
    try:
        total = len(chunk.cameras)
        if total:
            aligned = sum(1 for c in chunk.cameras if c.transform)
            print(f"  相机对齐: {aligned}/{total} ({100.0 * aligned / total:.1f}%)")
    except Exception:
        pass
    try:
        if chunk.tie_points is not None and chunk.tie_points.points is not None:
            valid = sum(1 for p in chunk.tie_points.points if p.valid)
            print(f"  连接点: {valid:,} (有效)")
    except Exception:
        pass
    try:
        f = Metashape.TiePoints.Filter()
        f.init(chunk, Metashape.TiePoints.Filter.ReprojectionError)
        values = list(f.values)
        if values:
            print(f"  重投影误差: 平均 {sum(values) / len(values):.3f} px, "
                  f"最大 {max(values):.3f} px")
    except Exception:
        pass
    for line in extra:
        if line:
            print(f"  {line}")
    print("=" * 60)


def pipeline_noninteract(
    photos_folder=None,
    export_path=None,
    report_project_name=None,
    metashape_language=DEFAULT_METASHAPE_LANGUAGE,
    resume_project=None,
    extract_path=None,
    match_downscale=None,
    depth_downscale=None,
    dem_max_resolution=None,
    ortho_max_resolution=None,
    workitem_size_cameras=None,
    refine_seamlines=None,
    export_epsg=None,
):
    """
    非交互式完整流程自动化

    Args:
        photos_folder: 照片文件夹路径，如果为None则使用默认路径
        export_path: TIFF导出路径，如果为None则使用默认路径
        resume_project: 已保存的 .psx 工程路径; 提供时进入断点恢复模式，
            自动检测已完成阶段（照片/匹配/对齐/深度图/点云/DEM/正射/成品）
            并逐级跳过，从第一个未完成阶段继续
        extract_path: 提取影像输出路径; None 表示不生成提取影像
        match_downscale: 照片匹配分辨率档位; None 对齐GUI默认 1(High)
        depth_downscale: 深度图分辨率档位; None 对齐GUI默认 4(Medium)
        dem_max_resolution: DEM 分辨率上限 (米/像素); None=Metashape 默认; 0 同默认
        ortho_max_resolution: 正射影像分辨率上限 (米/像素); None=原生分辨率;
            0 同原生
        workitem_size_cameras: 匹配/深度图单任务相机数上限 (Metashape 2.1+);
            None 表示使用 Metashape 默认; 不支持的版本自动忽略
        refine_seamlines: 是否优化拼接线; None/True 开启(默认), False 关闭。
            内存开销大, 大测区内存紧张时用 --no-refine-seamlines 关闭
        export_epsg: 导出重投影; None=不重投影(工程坐标系 WGS84),
            'cgcs2000'=自动选 CGCS2000 三度带, 'wgs84'/'wgs1984'/'utm'=自动选
            WGS84 UTM 带, 数字=显式 EPSG; 'auto' 已移除(传值直接报错)
    """
    print("=" * 60)
    print("Metashape非交互式完整流程自动化")
    print("=" * 60)
    configure_metashape_language(metashape_language)
    # Metashape 2.x 无内部日志开关(Settings.verbose 已移除),
    # 刷屏行由启动器读取线程过滤 (aqmi/utils/metashape_output.py)
    timer = StageTimer("可见光数据处理")
    try:
        # 获取照片文件夹路径
        if photos_folder is None:
            print("错误：必须指定照片文件夹路径")
            print("使用方法: python pipeline_noninteract.py <照片文件夹路径> --export-path <输出路径>")
            return False
        
        print(f"照片文件夹: {photos_folder}")
        
        if not os.path.exists(photos_folder):
            print(f"照片文件夹不存在: {photos_folder}")
            print("请提供正确的照片文件夹路径作为参数")
            print("使用方法: python pipeline_noninteract.py <照片文件夹路径> --export-path <输出路径>")
            return False
        
        # 处理导出路径
        if export_path is None:
            print("错误：必须指定--export-path参数")
            print("使用方法: python pipeline_noninteract.py <照片文件夹路径> --export-path <输出路径>")
            return False
        
        # 如果指定了导出路径，检查是文件还是文件夹
        if os.path.isdir(export_path) or export_path.endswith(os.sep):
            # 如果是指定的文件夹路径，在文件夹内创建默认文件名
            export_dir = export_path.rstrip(os.sep)
            export_path = os.path.join(export_dir, "orthomosaic_export.tif")
        else:
            # 如果是指定的文件路径，获取其目录
            export_dir = os.path.dirname(export_path)
        
        # 确保导出目录存在
        if export_dir and not os.path.exists(export_dir):
            os.makedirs(export_dir, exist_ok=True)
            print(f"已创建导出目录: {export_dir}")
        
        # 项目文件和TIFF文件都保存在同一个目录中
        project_base = export_dir
        print(f"项目文件和TIFF文件将保存到: {project_base}")
        print(f"最终TIFF文件: {export_path}")
        print(f"调试信息:")
        print(f"  - export_dir: {export_dir}")
        print(f"  - project_base: {project_base}")
        
        # 确保项目目录存在
        if not os.path.exists(project_base):
            os.makedirs(project_base, exist_ok=True)
            print(f"已创建项目目录: {project_base}")
        
        # 初始化项目 / 断点恢复
        point_cloud_project = os.path.join(project_base, "06_point_cloud.psx")
        working_project = resume_project or point_cloud_project
        if resume_project:
            print(f"\n[0/11] 断点恢复: 打开已有工程...")
            if not os.path.exists(resume_project):
                print(f"错误: 恢复工程不存在: {resume_project}")
                return False
            doc = Metashape.Document()
            doc.open(resume_project)
            chunk = None
            for c in doc.chunks:
                if c.cameras and len(c.cameras) > 0:
                    chunk = c
                    break
            if chunk is None:
                print(f"错误: 工程中没有包含照片的 chunk: {resume_project}")
                return False
            print(f"已恢复工程: {resume_project}")
            print(f"使用chunk: {chunk.label!r}, 照片: {len(chunk.cameras)}")
        else:
            doc = Metashape.Document()
            chunk = doc.addChunk()
        already = _detect_completed_stages(chunk)
        if resume_project:
            print("断点检测: " + ", ".join(
                f"{key}={'✓' if value else '✗'}" for key, value in already.items()))

        # 分辨率档位: 全部显式指定, 缺省对齐 Metashape GUI 默认
        # (匹配精度 High=1; 深度图质量 Medium=4; 正射原生分辨率)
        if match_downscale is None:
            match_downscale = 1
        if depth_downscale is None:
            depth_downscale = 4
        if refine_seamlines is None:
            refine_seamlines = True
        # 0 表示显式要求原生/默认分辨率
        if dem_max_resolution == 0:
            dem_max_resolution = None
        if ortho_max_resolution == 0:
            ortho_max_resolution = None
        print(f"匹配 downscale={match_downscale}; 深度图 downscale={depth_downscale}; "
              f"DEM分辨率={dem_max_resolution or '默认'}; "
              f"正射分辨率={ortho_max_resolution or '原生'}; "
              f"单任务相机数={workitem_size_cameras or '默认'}; 接缝线优化={refine_seamlines}"
              f" (可用 --match-downscale/--depth-downscale/--ortho-max-resolution/--dem-max-resolution 等覆盖)")

        # 1. 照片导入
        timer.start("1. 照片导入")
        if already["photos"]:
            print("[1/11] 工程已含照片，跳过导入")
        else:
            print(f"\n[1/11] 照片导入...")
            if not import_photos(chunk, photos_folder):
                print("ERROR: 照片导入失败")
                return False
            # 阶段落盘: 断点可从导入后恢复
            chunk = save_project_rebind_chunk(doc, chunk, working_project)
            print(f"工程已保存: {working_project}")

        # 2. 照片匹配
        timer.start("2. 照片匹配")
        if already["tie_points"]:
            print("[2/11] 工程已含连接点，跳过照片匹配")
        else:
            print(f"\n[2/11] 照片匹配...")
            if not match_photos(chunk, downscale=match_downscale,
                                keypoint_limit=40000, keypoint_limit_per_mpx=1000,
                                tiepoint_limit=4000, filter_stationary_points=False,
                                workitem_size_cameras=workitem_size_cameras):
                print("ERROR: 照片匹配失败")
                return False
            # 阶段落盘: 断点可从匹配后恢复
            chunk = save_project_rebind_chunk(doc, chunk, working_project)
            print(f"工程已保存: {working_project}")
        
        # 3. 相机对齐
        timer.start("3. 相机对齐与优化")
        if already["aligned"]:
            unaligned_labels = [c.label for c in chunk.cameras if not c.transform]
            if unaligned_labels:
                print(f"[3/11] 相机已对齐，跳过对齐与优化（其中 {len(unaligned_labels)} 张照片未对齐）:")
                for label in unaligned_labels:
                    print(f"  未对齐: {label}")
            else:
                print("[3/11] 相机已对齐，跳过对齐与优化")
        else:
            print(f"\n[3/11] 相机对齐...")
            if not align_cameras(chunk):
                print("ERROR: 相机对齐失败")
                return False

            # 4. 相机优化
            print(f"\n[4/11] 相机优化...")

            # 对齐完成后显式设置 GPS 精度，让 Bundle Adjustment 将已建立的良好几何
            # 整体对齐到 GPS，而非从零开始就被紧约束锁死（可避免单航线场景扭曲）
            apply_camera_accuracy(chunk)

            # 关键：optimizeCameras 是局部优化，无法纠正 alignCameras 阶段漂出的大偏移
            # （如单航线 120m 架次 ~86m 东偏）。先对整个重建做刚性对齐（平移+旋转+缩放）
            # 把重建拉回 GPS 参考坐标，再由 optimizeCameras 做精细优化。
            try:
                chunk.updateTransform()
                print("已执行 chunk.updateTransform() 刚性对齐到 GPS 参考坐标")
            except Exception as e:
                print(f"chunk.updateTransform() 失败，继续优化: {e}")

            if not optimize_cameras(chunk):
                print("ERROR: 相机优化失败")
                return False

            # 阶段落盘: 断点可从对齐/优化后恢复
            chunk = save_project_rebind_chunk(doc, chunk, working_project)
            print(f"工程已保存: {working_project}")
        
        # 5. 深度图生成
        timer.start("5. 深度图生成")
        if already["depth_maps"]:
            print("[5/11] 工程已含深度图，跳过")
        else:
            print(f"\n[5/11] 深度图生成...")
            if not build_depth_maps(chunk, downscale=depth_downscale,
                                    workitem_size_cameras=workitem_size_cameras):
                print("ERROR: 深度图生成失败")
                return False

        # 6. 点云生成
        # 点云间距用 GUI/API 默认 0.1m (曾用 0.05m 更密档, 已对齐默认)
        timer.start("6. 点云生成")
        did_point_cloud = False
        if already["point_cloud"]:
            print("[6/11] 工程已含点云，跳过生成与重新加载")
        else:
            print(f"\n[6/11] 点云生成...")
            if not build_point_cloud(chunk, points_spacing=0.1, point_colors=True):
                print("ERROR: 点云生成失败")
                return False
            did_point_cloud = True

            # 保存包含点云数据的项目文件（关键节点）
            print("保存包含点云数据的项目文件...")
            doc.save(working_project)
            print(f"已保存: {working_project}")

            # DEM生成需要重新加载点云项目文件
            print("重新加载点云项目文件以确保数据完整性...")
            doc.open(working_project)

            # 遍历所有chunk，找到包含有效数据的chunk
            print("查找包含有效数据的chunk...")
            valid_chunk = None

            for i, chunk in enumerate(doc.chunks):
                print(f"检查chunk[{i}]: {chunk.label}")

                # 检查chunk是否包含必要数据
                if chunk.cameras and len(chunk.cameras) > 0:
                    print(f"  - 相机数量: {len(chunk.cameras)}")

                    # 检查是否有对齐的相机
                    aligned_cameras = sum(1 for camera in chunk.cameras if camera.transform)
                    print(f"  - 对齐相机数量: {aligned_cameras}")

                    # 检查点云数据
                    if chunk.point_cloud:
                        print(f"  - 点云数据: 存在")
                        point_count = getattr(chunk.point_cloud, "point_count", "未知")
                        print(f"  - 点云点数: {point_count}")
                        valid_chunk = chunk
                        break
                    else:
                        print(f"  - 点云数据: 不存在")
                else:
                    print(f"  - 相机数量: 0")

            if valid_chunk is None:
                print("未找到包含有效数据的chunk")
                print("可用的chunk:")
                for i, chunk in enumerate(doc.chunks):
                    print(f"  chunk[{i}]: {chunk.label}")
                    if chunk.cameras:
                        print(f"    相机数量: {len(chunk.cameras)}")
                    if chunk.point_cloud:
                        print(f"    点云: 存在")
                    else:
                        print(f"    点云: 不存在")
                return False

            # 使用找到的有效chunk
            chunk = valid_chunk
            print(f"使用chunk: {chunk.label}")

            # 验证点云数据
            if chunk.point_cloud:
                print(f"点云数据验证成功: {type(chunk.point_cloud)}")
                # Metashape 2.x: 点数用 point_count 属性 (points 已移除)
                point_count = getattr(chunk.point_cloud, "point_count", 0)
                if point_count:
                    print(f"点云包含 {point_count:,} 个点")
                else:
                    print("无法获取点云详细统计")
            else:
                print("ERROR: 点云数据验证失败")
                return False

        # 7. DEM生成
        timer.start("7. DEM生成")
        if already["dem"]:
            print("[7/11] 工程已含DEM，跳过")
        else:
            print(f"\n[7/11] DEM生成...")
            if not build_dem(chunk, resolution=dem_max_resolution):
                print("ERROR: DEM生成失败")
                return False
            # 阶段落盘: 断点可从DEM后恢复
            chunk = save_project_rebind_chunk(doc, chunk, working_project)
            print(f"工程已保存: {working_project}")
        
        # 8. 正射影像生成
        timer.start("8. 正射影像生成")
        if already["ortho"]:
            print("[8/11] 工程已含正射影像，跳过重建")
        else:
            print(f"\n[8/11] 正射影像生成...")
            # 检查是否有DEM，优先使用DEM数据
            if chunk.elevation:
                surface_data = Metashape.ElevationData
                print("使用DEM数据作为表面数据源")
            else:
                surface_data = Metashape.ModelData
                print("使用模型数据作为表面数据源")

            if not build_orthomosaic(chunk, surface_data=surface_data,
                                     resolution=ortho_max_resolution,
                                     refine_seamlines=refine_seamlines):
                print("ERROR: 正射影像生成失败")
                return False

        # 保存最终项目文件（包含完整的正射影像数据）
        final_project = os.path.join(project_base, "08_orthomosaic_final.psx")
        chunk = save_project_rebind_chunk(doc, chunk, final_project)
        print(f"已保存最终项目文件: {final_project}")

        # 9. 导出正射影像
        timer.start("9. 导出正射影像")
        native_export_path = get_native_orthomosaic_path(export_path)
        # 提取影像仅在显式指定输出路径时生成
        extract_export_path = extract_path
        extract_done = (extract_export_path is None
                        or os.path.isfile(extract_export_path))

        if os.path.isfile(native_export_path) and extract_done:
            print(f"[9/11] 成品已存在，跳过导出: {native_export_path}")
            print("（如需强制重新导出，请先删除成品文件）")
        else:
            print(f"\n[9/11] 导出正射影像...")

            # 缺省导出到目标路径不做坐标转换(与原始无人机 WGS84 一致);
            # --epsg cgcs2000/wgs84=按经度自动选带, 数字=显式 EPSG
            export_source_path = native_export_path

            export_projection = resolve_export_projection(chunk, export_epsg)
            if not export_orthomosaic(chunk, export_source_path,
                                      projection=export_projection):
                print("ERROR: 正射影像导出失败")
                return False

            print(f"已导出: {export_source_path}")

        # 10. 生成提取影像（保持与原始无人机坐标一致，不做坐标转换）
        timer.start("10. 提取影像")
        if extract_export_path is None:
            print("[10/11] 未指定提取影像输出路径，跳过提取影像生成")
        elif os.path.isfile(extract_export_path):
            print(f"[10/11] 提取影像已存在，跳过: {extract_export_path}")
        elif not os.path.isfile(native_export_path):
            print("[10/11] 正射成品不存在，跳过提取影像生成")
        else:
            print(f"\n[10/11] 生成提取影像...")
            if not build_extract_outputs_without_projection(
                native_export_path,
                extract_export_path,
            ):
                return False

        # 为原始 rgb.tif 构建金字塔（默认启用，供 ArcMap 全分辨率快速打开;
        # 已存在 .ovr 时自动跳过）。
        # raster_preview 依赖 numpy/GDAL, Metashape 内嵌 Python 没有,
        # 派发到项目 venv 子进程执行 (与多光谱管线同一机制)
        timer.start("金字塔构建(.ovr)")
        try:
            from aqmi.utils.venv_runner import run_code_in_project_venv

            if os.path.isfile(native_export_path):
                code = (
                    "from aqmi.utils.raster_preview import build_raster_pyramids; "
                    f"build_raster_pyramids({native_export_path!r})"
                )
                run_code_in_project_venv(code, "rgb.tif pyramid building")
        except Exception as e:
            print(f"警告: rgb.tif 金字塔构建失败（不影响成果）: {e}")
        
        # 11. 生成报告（跟随 Metashape 当前语言，默认已设置为简体中文）
        timer.start("11. 处理报告")
        print(f"\n[11/11] 生成处理报告...")
        try:
            # 导入英文报告模块
            from export_english_report import export_english_report
            
            # 生成项目名称
            project_name = resolve_report_project_name_fallback(
                report_project_name,
                export_path,
                photos_folder,
            )
            
            # 生成报告文件名
            report_filename = "processing_report.pdf"
            report_path = os.path.join(project_base, report_filename)
            
            # 生成报告（Metashape会根据语言设置自动选择语言）
            success = export_english_report(chunk, report_path, {
                "title": f"{project_name} - 质量检测报告",
                "description": f"{project_name}的质量检测报告",
                "location": "项目区域",
                "operator": "项目团队",
                "project_name": project_name
            })
            
            if success:
                print(f"✓ 处理报告生成成功: {report_filename}")
                print(f"  Metashape报告语言设置: {metashape_language or '当前设置'}")
                
                # 检查文件大小
                if os.path.exists(report_path):
                    file_size = os.path.getsize(report_path) / 1024  # KB
                    print(f"  文件大小: {file_size:.1f} KB")
                else:
                    print("  警告: 报告文件路径存在但文件不存在")
                    report_path = None
            else:
                print("  报告生成失败")
                report_path = None
                
        except Exception as e:
            print(f"  报告生成出错: {e}")
            import traceback
            traceback.print_exc()
            report_path = None

        # 清理中间工程文件 06_point_cloud.psx/.files（其数据已完整包含在 08_orthomosaic_final.psx 中）
        timer.start("资源清理")
        try:
            import shutil
            point_cloud_files = os.path.splitext(point_cloud_project)[0] + ".files"
            for stale_path in (point_cloud_project, point_cloud_files):
                if os.path.exists(stale_path):
                    if os.path.isdir(stale_path):
                        shutil.rmtree(stale_path, ignore_errors=True)
                    else:
                        os.remove(stale_path)
            print(f"已清理中间工程文件: 06_point_cloud.psx/.files")
        except Exception as cleanup_error:
            print(f"清理 06_point_cloud 工程文件失败（不影响成果）: {cleanup_error}")
        print(f"Metashape 工程文件已保留: 08_orthomosaic_final.psx")

        print(f"\n" + "=" * 60)
        print("流程完成！")
        print("=" * 60)
        report_file = report_path if (
            'report_path' in locals() and report_path and os.path.isfile(report_path)
        ) else None
        _print_run_summary(
            chunk,
            products=[native_export_path, extract_export_path, report_file],
            bands="3 (RGB)",
            extra=[f"工程文件: {final_project}"],
        )

        return True

    except Exception as e:
        print(f"ERROR: 流程执行失败: {str(e)}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        timer.summary()

if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Metashape非交互式完整快速拼接流程自动化")
    parser.add_argument("photos_folder", help="照片文件夹路径（必需参数）")
    parser.add_argument("--export-path", required=True, help="TIFF导出路径（必需参数，可以是文件夹或.tif文件）")
    parser.add_argument("--report-project-name", help="处理报告中的项目名称（可选）")
    parser.add_argument("--resume-project", default=None,
                        help="断点恢复: 已保存的 .psx 工程路径; 自动检测已完成阶段并逐级跳过")
    parser.add_argument("--extract-output", default=None,
                        help="提取影像输出路径; 缺省不生成提取影像")
    parser.add_argument("--match-downscale", type=int, default=None,
                        help="照片匹配分辨率档位; 缺省1(GUI默认High)")
    parser.add_argument("--depth-downscale", type=int, default=None,
                        help="深度图分辨率档位; 缺省4(GUI默认Medium)")
    parser.add_argument("--ortho-max-resolution", type=float, default=None,
                        help="正射影像分辨率上限(米/像素); 缺省原生分辨率, 0同原生")
    parser.add_argument("--dem-max-resolution", type=float, default=None,
                        help="DEM分辨率上限(米/像素); 缺省Metashape默认, 0同默认")
    parser.add_argument("--workitem-size-cameras", type=int, default=None,
                        help="匹配/深度图单任务相机数上限(Metashape 2.1+), 降低可省内存")
    parser.add_argument("--refine-seamlines", action=argparse.BooleanOptionalAction,
                        default=None,
                        help="拼接线优化(默认开启); 大测区内存紧张时用 --no-refine-seamlines 关闭")
    parser.add_argument("--epsg", default=None,
                        help="导出重投影: 缺省不投影(WGS84经纬度); cgcs2000=自动选CGCS2000三度带; wgs84/utm=自动选WGS84 UTM带; 数字=显式EPSG")
    parser.add_argument(
        "--metashape-language",
        default=DEFAULT_METASHAPE_LANGUAGE,
        help="Metashape界面/报告语言，默认 zh_CN（简体中文）",
    )

    args = parser.parse_args()

    # 运行主流程
    success = pipeline_noninteract(
        args.photos_folder,
        args.export_path,
        report_project_name=args.report_project_name,
        metashape_language=args.metashape_language,
        resume_project=args.resume_project,
        extract_path=args.extract_output,
        match_downscale=args.match_downscale,
        depth_downscale=args.depth_downscale,
        dem_max_resolution=args.dem_max_resolution,
        ortho_max_resolution=args.ortho_max_resolution,
        workitem_size_cameras=args.workitem_size_cameras,
        refine_seamlines=args.refine_seamlines,
        export_epsg=args.epsg,
    )
    
    if success:
        print("\n非交互式完整流程自动化快速拼接成功!")
        sys.exit(0)
    else:
        print("\nERROR: 非交互式完整流程自动化快速拼接失败!")
        sys.exit(1)
