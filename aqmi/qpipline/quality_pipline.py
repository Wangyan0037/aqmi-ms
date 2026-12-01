from __future__ import annotations

from typing import Optional, List, Dict, Tuple
import os

from pydantic import BaseModel

# joint（Metashape）
from aqmi.joint.run_pipeline_runner import process as run_joint_pipeline

# fog
from aqmi.log import get_logger
from aqmi.qt.fog_detect.fog_detection import FogDetector, get_image_files

# stability
from aqmi.qt.project.coverage_analyzer import CoverageAnalyzer
from aqmi.qt.stability.height_consistance import (
    HeightConsistencyDetector,
    extract_exif_from_photos,
    save_exif_to_csv,
)

# project
from aqmi.qt.project.exif_extractor import AttitudeAngleExtractor
from aqmi.qt.project.flight_path_analyzer import FlightPathAnalyzer
from aqmi.qt.project.overlap_analyzer import OverlapAnalyzer
from aqmi.qt.project.tilt_swing_analyzer import TiltSwingAnalyzer
from aqmi.qt.project.geo_utils import angle_diff, project_along_cross
from aqmi.server.schema import QTResource
from aqmi.utils.text import split_fetch

logger = get_logger(__name__)


class QualityModel(BaseModel):
    """
    字段含义：
    - camera_model: 相机型号（主型号）
    - forward_overlap: 前向重叠度（0~1，平均）
    - side_overlap: 旁向重叠度（0~1，平均）
    - coverage_ratio: 覆盖度（0~1）
    - tilt_angle_deg: 倾斜角（°，平均）
    - swing_angle_deg: 旋偏角（°，平均）
    - path_curvature: 航线弯曲度（平均弯曲度）
    - sharpness: 清晰度（拉普拉斯方差，平均）
    - height_diff_level: 航高保持等级 优秀 良好是正常 其他是异常
    - fog_ratio: 有雾比例（0~1）
    - ave_v_mean: 亮度 aveV 的平均值（0~1）
    - gsd:地面分辨率
    - relief_px: 像点位移
    
    --loophole:漏洞
    --flare:水面反光耀斑
    """
    
    cameraModel: Optional[str]
    forwardOverlap: float
    sideOverlap: float
    coverageRatio: float
    tiltAngleDeg: float
    swingAngleDeg: float
    pathCurvature: float
    sharpness: float
    heightDiffLevel: Optional[str]
    fogRatio: float
    aveVMean: float
    gsd: float
    reliefPx: float


class QualityPipeline:
    """
    质检参数对象：聚合 joint → fog → stability → project 各脚本产出的关键指标。
    """

    def run(self,
            resource: QTResource,
            photo_folder: str,
            output_dir: Optional[str] = None,
            metashape_path: Optional[str] = None) -> QualityModel:
        """
        按顺序执行 joint → fog → stability → project 模块，获取参数。
        """
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)
        
        # 1) joint: 运行 Metashape 管线（如需）
        #    依赖用户环境变量或配置中的 metashape 路径
        try:
            metashap_output_path = os.path.join(
                output_dir, 'joint', f'{split_fetch(resource.regionName, '/', True)}_{resource.regionCode}')
            report_project_name = self._resolve_report_project_name(resource, metashap_output_path)
            # 服务端 /extract 地块提取依赖 <stem>_extract.tif，显式指定生成;
            # （管线默认不生成提取影像）
            joint_extract_path = metashap_output_path + '_extract.tif'
            joint_success = run_joint_pipeline(
                photo_folder,
                metashap_output_path,
                metashape_path=metashape_path,
                report_project_name=report_project_name,
                extract_path=joint_extract_path,
            )
            if not joint_success:
                raise RuntimeError("image joint failed")

            # 输出 tif 统一构建外置金字塔（原图 + 提取影像），供 GIS 软件快速打开
            try:
                from aqmi.utils.raster_preview import build_raster_pyramids

                for tif_path in (metashap_output_path + '.tif', joint_extract_path):
                    if os.path.isfile(tif_path):
                        build_raster_pyramids(tif_path)
            except Exception as e:
                logger.warning(f"金字塔构建失败: {e}")
        except Exception as e:
            logger.error(f"image joint error {str(e)}")
            raise e
        
        # 2) fog: 雾检测，拿到 fog_ratio 与 aveV 平均值
        fog_ratio, ave_v_mean = self._compute_fog_metrics(
            photo_folder, output_dir)
        
        # 3) stability: 航高保持等级
        height_diff_level = self._compute_stability_metrics(
            photo_folder, output_dir)
        
        # 4) project: EXIF/姿态/重叠/弯曲度/清晰度，相机型号
        (
            camera_model,
            forward_overlap,
            side_overlap,
            coverage_ratio,
            tilt_avg,
            swing_avg,
            path_curvature,
            sharpness_avg,
            avg_gsd,
            relief_px,
        ) = self._compute_project_metrics(photo_folder)

        return QualityModel(
            cameraModel=camera_model,
            forwardOverlap=round(forward_overlap * 100.0, 2),
            sideOverlap=round(side_overlap * 100.0, 2),
            coverageRatio=round(coverage_ratio * 100.0, 2),
            tiltAngleDeg=round(tilt_avg, 2),
            swingAngleDeg=round(swing_avg, 2),
            pathCurvature=round(path_curvature , 2),
            sharpness=round(sharpness_avg, 0),
            heightDiffLevel=height_diff_level,
            fogRatio=round(fog_ratio * 100.0, 2),
            aveVMean=round(ave_v_mean, 2),
            gsd=round(avg_gsd, 3),
            reliefPx=round(relief_px, 2),
        )

    @staticmethod
    def _resolve_report_project_name(resource: QTResource, export_base_path: str) -> str:
        candidates = [
            resource.taskName,
            (
                f"{split_fetch(resource.regionName, '/', True)}_{resource.regionCode}"
                if resource.regionName and resource.regionCode
                else None
            ),
            resource.orderId,
            split_fetch(resource.regionName, '/', True) if resource.regionName else None,
            os.path.basename(export_base_path),
        ]

        for candidate in candidates:
            if candidate:
                candidate_text = str(candidate).strip()
                if candidate_text:
                    return candidate_text

        return os.path.basename(export_base_path)
    
    @staticmethod
    def _compute_fog_metrics(photo_folder: str, output_dir: Optional[str]) -> Tuple[float, float]:
        # 使用公开的 detect_fog_in_photos 产出 fog_ratio
        image_files = get_image_files(photo_folder)
        detector = FogDetector()
        results = detector.process_images(image_files)
        total_count = len(results)
        fog_count = sum(1 for r in results if r.get(
            'fog_level') == 'fog') if results else 0
        fog_ratio = (fog_count / total_count) if total_count > 0 else 0.0
        ave_v_values = [r.get("aveV") for r in results if isinstance(
            r.get("aveV"), (int, float, float))]
        ave_v_mean = float(sum(ave_v_values) /
                           len(ave_v_values)) if ave_v_values else 0.0
        return fog_ratio, ave_v_mean

    @staticmethod
    def _compute_stability_metrics(photo_folder: str, output_dir: Optional[str]) -> Optional[str]:
        # 提取 EXIF → 保存 CSV → 运行高度一致性分析，并返回稳定性等级
        df = extract_exif_from_photos(photo_folder)
        if df.empty:
            return None
        csv_path = None
        if output_dir:
            csv_path = os.path.join(output_dir, "exif_data_for_stability.csv")
        csv_path = save_exif_to_csv(df, csv_path)

        detector = HeightConsistencyDetector()
        # 走相同的分析流程以获得结果
        loaded_df = detector.load_exif_csv(csv_path)
        height_df = detector.prepare_height_data(loaded_df)
        if height_df.empty:
            return None
        analysis = detector.analyze_height_consistency(height_df)
        stability = analysis.get("稳定性评估", {})
        level = stability.get("稳定性等级") if isinstance(stability, dict) else None
        return level
    
    @staticmethod
    def _estimate_footprint_dimensions(record: Dict) -> Tuple[Optional[float], Optional[float]]:
        """
        根据 EXIF 估算地面足迹尺寸（米）：foot_length(沿航向) 和 foot_width(横向)。
        使用公式：GSD = H * sensor_width_mm / (f_mm * image_width_px)
        foot_width = GSD * image_width_px = H * sensor_width_mm / f_mm
        foot_length 按图像纵横比估算：sensor_height_mm = sensor_width_mm * (ImageHeight/ImageWidth)
        foot_length = H * sensor_height_mm / f_mm
        """
        h = record.get('RelativeAltitude')
        f_mm = record.get('FocalLength')
        sensor_w_mm = record.get('SensorWidth')
        img_w = record.get('ImageWidth')
        img_h = record.get('ImageHeight')
        try:
            if not all([h, f_mm, sensor_w_mm, img_w, img_h]):
                return None, None
            # 计算传感器高度（mm）
            sensor_h_mm = float(sensor_w_mm) * float(img_h) / float(img_w)
            foot_width_m = float(h) * float(sensor_w_mm) / float(f_mm)
            foot_length_m = float(h) * float(sensor_h_mm) / float(f_mm)
            # 合理性保护
            if foot_width_m <= 0 or foot_length_m <= 0:
                return None, None
            return foot_length_m, foot_width_m
        except Exception:
            return None, None

    @staticmethod
    def _compute_project_metrics(photo_folder: str) -> Tuple[Optional[str], float, float, float, float, float, float, float, float, float]:
        # 使用 AttitudeAngleExtractor 提取信息
        extractor = AttitudeAngleExtractor()
        image_files = get_image_files(photo_folder)
        results: List[Dict] = []
        for p in image_files:
            res = extractor.extract_attitude_from_exif(p)
            if res:
                results.append(res)

        # 相机型号（频次最高）
        camera_model = None
        model_stats: Dict[str, int] = {}
        for r in results:
            model = r.get("CameraModel")
            if model:
                model_stats[model] = model_stats.get(model, 0) + 1
        if model_stats:
            camera_model = max(model_stats.items(), key=lambda kv: kv[1])[0]

        # 构建 project 空间分析输入
        photos_for_analysis: List[Dict] = []
        for r in results:
            latlon = None
            gps = r.get('GPSCoord')
            if gps is None:
                pass
            elif isinstance(gps, tuple) and len(gps) == 2:
                latlon = (gps[0], gps[1])
            elif isinstance(gps, dict) and 'latlon' in gps:
                latlon = gps['latlon']
            # 足迹尺寸
            foot_length = r.get('FootLength') or r.get('foot_length')
            foot_width = r.get('FootWidth') or r.get('foot_width')
            if (foot_length is None) or (foot_width is None):
                fl, fw = QualityPipeline._estimate_footprint_dimensions(r)
                if fl is not None and fw is not None:
                    foot_length, foot_width = fl, fw
            if latlon is None:
                continue
            photo_item = {
                'latlon': latlon,
                'foot_length': foot_length,
                'foot_width': foot_width,
                'file_path': r.get('file_path') or r.get('File Path') or r.get('FilePath'),
            }
            photos_for_analysis.append(photo_item)

        # 航段划分 + 弯曲度
        flight_path_analyzer = FlightPathAnalyzer(
            heading_change_threshold_deg=170.0)
        legs = flight_path_analyzer.split_into_legs_by_heading(
            photos_for_analysis)
        if legs:
            path_curvature = sum(leg['弯曲度']
                                 for leg in legs) / max(len(legs), 1)
        else:
            path_curvature = 0.0
        # 添加航段划分的调试信息
        logger.info(f"航段划分结果 - 总航段数: {len(legs)}, 阈值: 170.0°")
        # 前向重叠
        overlap_analyzer = OverlapAnalyzer()
        forward_overlaps: List[float] = []
        if legs:
            for leg in legs:
                leg_photos = photos_for_analysis[leg['起始索引']: leg['结束索引'] + 1]
                fol = overlap_analyzer.calculate_forward_overlap(
                    leg_photos, leg['航向角'])
                forward_overlaps.append(float(fol))
        forward_overlap = (sum(forward_overlaps) /
                           len(forward_overlaps)) if forward_overlaps else 0.0
        # 旁向重叠（改进算法，避免之字形轨迹计算异常）
        side_values: List[float] = []
        if legs and len(legs) >= 2:
            # 使用主方向（0-180°折叠后均值）作为全局参考航向
            headings = [leg['航向角'] for leg in legs]
            # 将航向折叠到与第一段同向的半圆，避免180°翻转影响
            base = headings[0]
            folded = []
            for h in headings:
                d = angle_diff(h, base)
                folded.append((base + d) % 360)
            # 取折叠后的均值作为主方向
            global_ref_heading = float(sum(folded) / len(folded))
            global_ref_point = photos_for_analysis[0]['latlon']
            
            # 为所有照片计算基于全局参考的cross_track
            for photo in photos_for_analysis:
                _, cross = project_along_cross(
                    global_ref_point, photo['latlon'], global_ref_heading)
                photo['global_cross_track'] = cross
            
            # 添加调试信息：检查横向距离分布
            cross_tracks = [p.get('global_cross_track', 0) for p in photos_for_analysis]
            # 计算相邻航段之间的旁向重叠
            for i in range(len(legs) - 1):
                leg1 = legs[i]
                leg2 = legs[i + 1]
                leg1_photos = photos_for_analysis[leg1['起始索引']: leg1['结束索引'] + 1]
                leg2_photos = photos_for_analysis[leg2['起始索引']: leg2['结束索引'] + 1]

                # 检查是否为反向航段（之字形轨迹）
                heading_diff_abs = abs(angle_diff(leg1['航向角'], leg2['航向角']))
            
                # 如果是之字形轨迹（航向差异接近180度），使用特殊计算
                if heading_diff_abs > 150:  # 角度差异大于150度，认为是之字形
                    # 对于之字形轨迹，计算实际的空间重叠
                    # 稳健版（中位数+截尾）
                    side_overlap_zigzag = overlap_analyzer.calculate_zigzag_sidelap_robust(
                        leg1_photos, leg2_photos)
                    side_values.append(side_overlap_zigzag)
                else:
                    # 正常航段，使用原有方法
                    res = overlap_analyzer.calculate_sidelap_with_cross(
                        leg1_photos, leg2_photos, cross_key='global_cross_track')
                    standard_overlap = float(res.get("平均值", 0.0))
                    side_values.append(standard_overlap)
        side_overlap = (sum(side_values) / len(side_values)
                        ) if side_values else 0.0

        
        # 覆盖度
        coverage_analyzer = CoverageAnalyzer(grid_resolution_m=20.0)
        coverage_ratio = float(coverage_analyzer.calculate_coverage(
            photos_for_analysis)) if photos_for_analysis else 0.0
        # 倾斜/旋偏角与清晰度（平均）
        tilt_swing_analyzer = TiltSwingAnalyzer()
        tilt_values: List[float] = []
        swing_values: List[float] = []
        sharp_values: List[float] = []

        for r in results:
            att = r.get('飞行姿态数据') or r.get('attitude_data') or {}
            g_pitch = att.get('GimbalPitchDegree')
            g_roll = att.get('GimbalRollDegree')
            g_yaw = att.get('GimbalYawDegree')
            f_yaw = att.get('FlightYawDegree')

            if g_pitch is not None and g_roll is not None:
                try:
                    tilt_values.append(
                        float(tilt_swing_analyzer.calculate_tilt_angle(float(g_pitch), float(g_roll))))
                except Exception:
                    pass

            if (g_yaw is not None) and (f_yaw is not None):
                try:
                    swing_values.append(float(tilt_swing_analyzer.calculate_swing_angle(
                        float(f_yaw), float(g_yaw), float(g_pitch or 0.0), float(g_roll or 0.0))))
                except Exception:
                    pass

            # 清晰度
            sharp = r.get('Sharpness')
            if isinstance(sharp, (int, float)):
                sharp_values.append(float(sharp))

        tilt_avg = (sum(tilt_values) / len(tilt_values)
                    ) if tilt_values else 0.0
        swing_avg = (sum(swing_values) / len(swing_values)
                     ) if swing_values else 0.0
        sharpness_avg = (sum(sharp_values) / len(sharp_values)
                         ) if sharp_values else 0.0
        # 计算平均 GSD
        gsd_values: List[float] = []
        for r in results:
            h = r.get('RelativeAltitude')
            f_mm = r.get('FocalLength')
            sensor_w_mm = r.get('SensorWidth')
            img_w = r.get('ImageWidth')
            if all([h, f_mm, sensor_w_mm, img_w]):
                try:
                    gsd_m = float(h) * float(sensor_w_mm) / \
                        (float(f_mm) * float(img_w))  # 单位：米/像素
                    if gsd_m > 0:
                        gsd_values.append(gsd_m)
                except Exception:
                    pass

        avg_gsd = (sum(gsd_values) / len(gsd_values)) if gsd_values else 0.0
        # 像点位移,像素
        altitudes = []
        for r in results:
            h_val = r.get('RelativeAltitude')
            if h_val is not None:
                try:
                    altitudes.append(float(h_val))
                except (ValueError, TypeError):
                    continue

        if not altitudes:
            relief_px = 0.0
        else:
            avg_h = sum(altitudes) / len(altitudes)

            # 获取r_px（图像宽度的一半）
            r_px = 1000.0
            if results:
                sample = results[0]
                img_w = sample.get('ImageWidth')
                if img_w:
                    try:
                        r_px = float(img_w) / 2.0
                    except Exception:
                        pass

            relief_values = []
            for r in results:
                h_photo = r.get('RelativeAltitude')
                if h_photo is None:
                    continue
                try:
                    h_photo = float(h_photo)
                    h_diff = abs(h_photo - avg_h)  # 相对高差绝对值
                    if h_photo > 0:
                        delta_r = (r_px * h_diff) / h_photo
                        relief_values.append(delta_r)
                except Exception:
                    continue

            relief_px = sum(relief_values) / \
                len(relief_values) if relief_values else 0.0

        return camera_model, forward_overlap, side_overlap, coverage_ratio, tilt_avg, swing_avg, path_curvature, sharpness_avg, avg_gsd, relief_px
    @staticmethod
    def _enhance_orthomosaic(input_tif_path: str, output_tif_path: str, **kwargs) -> bool:
        from aqmi.postprocess.enhance import enhance_orthomosaic

        return enhance_orthomosaic(input_tif_path, output_tif_path, **kwargs)
