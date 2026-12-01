from datetime import datetime
import os
from typing import List, Dict, Any
# from exif_extractor import AttitudeAngleExtractor
from aqmi.log import get_logger
from aqmi.qt.project.geo_utils import project_along_cross
from aqmi.qt.project.tilt_swing_analyzer import TiltSwingAnalyzer
from aqmi.qt.project.coverage_analyzer import CoverageAnalyzer
from aqmi.qt.project.overlap_analyzer import OverlapAnalyzer
from aqmi.qt.project.flight_path_analyzer import FlightPathAnalyzer

# 使用类型别名避免直接导入
AttitudeAngleExtractor = Any

logger = get_logger(__name__)


def generate_report_with_analysis(extractor: AttitudeAngleExtractor, results: List[Dict], output_path: str):
    """
    生成综合飞行分析报告（含姿态、覆盖、重叠、路径弯曲度、图像清晰度等）。
    """
    print(f"正在生成报告：{output_path}")

    # 初始化各分析器
    tilt_swing_analyzer = TiltSwingAnalyzer()
    coverage_analyzer = CoverageAnalyzer(grid_resolution_m=20.0)  # 网格分辨率20米
    overlap_analyzer = OverlapAnalyzer()
    flight_path_analyzer = FlightPathAnalyzer(
        heading_change_threshold_deg=90.0)  # 航向变化90度视为新航段
    # 为每张照片计算清晰度（Sharpness），并写入 results
    print("正在计算每张照片的清晰度...")
    for res in results:
        if 'error' not in res and 'file_path' in res and os.path.exists(res['file_path']):
            sharpness = FlightPathAnalyzer.calculate_sharpness(
                res['file_path'])
            res['Sharpness'] = sharpness  # 写入结果
        else:
            res['Sharpness'] = None  # 标记为无法计算

    # 准备用于空间分析的照片数据
    photos_for_analysis = []
    for res in results:
        if 'error' not in res and 'GPSCoord' in res:
            photo_data = {
                'latlon': res['GPSCoord'],
                'alt': res.get('RelativeAltitude'),
                'sensor_width': res.get('SensorWidth'),
                'focal_length': res.get('FocalLength'),
                'img_w': res.get('ImageWidth'),
                'img_h': res.get('ImageHeight'),
                'meta': res
            }
            # 计算地面采样距离(GSD)及足迹尺寸
            if photo_data['focal_length'] and photo_data['sensor_width'] and photo_data['img_w'] and photo_data['alt'] is not None:
                # 计算地面采样距离
                gsd = (photo_data['alt'] *
                       (photo_data['sensor_width'] / 1000.0) /
                       (photo_data['focal_length'] * photo_data['img_w']))

                photo_data['gsd'] = gsd
                photo_data['foot_width'] = gsd * photo_data['img_w']
                photo_data['foot_length'] = gsd * photo_data['img_h']
            photos_for_analysis.append(photo_data)

    # 执行各项分析
    tilt_swing_results = tilt_swing_analyzer.check_tilt_swing_for_photos(
        photos_for_analysis)
    coverage_ratio = coverage_analyzer.calculate_coverage(photos_for_analysis)
    legs = flight_path_analyzer.split_into_legs_by_heading(photos_for_analysis)
    # 计算全局参考点（使用第一条航线的起点）
    if legs and photos_for_analysis:
        ref_point = photos_for_analysis[0]['latlon']
        ref_heading = legs[0]['航向角']

        # 为每张照片添加cross_track字段
        for photo in photos_for_analysis:
            _, cross = project_along_cross(
                ref_point,
                photo['latlon'],
                ref_heading
            )
            photo['cross_track'] = cross
    # 前向重叠度分析
    forward_overlaps = []
    for leg in legs:
        leg_photos = photos_for_analysis[leg['起始索引']: leg['结束索引']+1]
        fol = overlap_analyzer.calculate_forward_overlap(
            leg_photos, leg['航向角'])
        forward_overlaps.append(fol)
    avg_forward_overlap = sum(forward_overlaps) / \
        len(forward_overlaps) if forward_overlaps else 0.0

    # 旁向重叠度分析（相邻航段之间）
    sidelap_results = {}
    for i in range(len(legs)-1):
        leg1_photos = photos_for_analysis[legs[i]['起始索引']: legs[i]['结束索引']+1]
        leg2_photos = photos_for_analysis[legs[i+1]
                                          ['起始索引']: legs[i+1]['结束索引']+1]
        sidelap_dict = overlap_analyzer.calculate_sidelap(
            leg1_photos, leg2_photos, legs[i]['航向角'], legs[i+1]['航向角'])
        sidelap_results[f"航段{i}-航段{i+1}"] = sidelap_dict

    # 图像清晰度统计
    sharpness_values = [res.get('Sharpness')
                        for res in results if res.get('Sharpness') is not None]
    # 航线弯曲度
    route_values = [sum(leg['弯曲度'] for leg in legs)/len(legs)]
    # 写入报告文件
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write("无人机飞行路径与姿态综合分析报告\n")
        f.write(f"生成时间: {datetime.now().strftime('%Y年%m月%d日 %H:%M:%S')}\n")
        f.write("-" * 40 + "\n")
        f.write("相机型号统计\n")
        f.write("-" * 40 + "\n")
        if extractor.stats.get('camera_models'):
            for model, count in extractor.stats['camera_models'].items():
                f.write(f"{model}: {count}张\n")
        else:
            f.write("未检测到相机型号数据\n")
        f.write("-" * 40 + "\n")
        f.write("飞行路径分析\n")
        f.write("-" * 40 + "\n")
        f.write(f"航段数量: {len(legs)}\n")
        f.write(f"航线弯曲度: {sum(leg['弯曲度'] for leg in legs)/len(legs):.2f}\n")
        f.write(f"前向重叠度: {avg_forward_overlap*100:.1f}%\n")
        f.write(f"旁向重叠度: \n")
        if sidelap_results:
            for key, value in sidelap_results.items():
                f.write(
                    f"  {key}: 平均值 {value['平均值']*100:.1f}%, 最大值 {value['最大值']*100:.1f}%\n,最小值 {value['最小值']*100:.1f}%\n")
        f.write(f"覆盖度: {coverage_ratio*100:.1f}%\n")
        f.write("-" * 40 + "\n")
        if sharpness_values:
            f.write(
                f"清晰度 - 最大值: {max(sharpness_values):.2f}, 最小值: {min(sharpness_values):.2f}, 平均值: {sum(sharpness_values)/len(sharpness_values):.2f}\n")
        f.write("-" * 40 + "\n")
        f.write("\n姿态角分析\n")
        f.write("-" * 40 + "\n")
        tilts = [
            r['TiltAngle(°)'] for r in tilt_swing_results if 'TiltAngle(°)' in r and r['TiltAngle(°)'] is not None]
        swings = [
            r['SwingAngle(°)'] for r in tilt_swing_results if 'SwingAngle(°)' in r and r['SwingAngle(°)'] is not None]

        if tilts:
            f.write(
                f"倾斜角- 最大: {max(tilts):.2f}°, 最小: {min(tilts):.2f}°, 平均: {sum(tilts)/len(tilts):.2f}°\n")
        if swings:
            f.write(
                f"旋偏角- 最大: {max(swings):.2f}°, 最小: {min(swings):.2f}°, 平均: {sum(swings)/len(swings):.2f}°\n")

        # 标记超出限制的照片
        bad_tilt_ids = [r['ID'] for r in tilt_swing_results if r.get(
            'TiltCheck') == 'Exceeded']
        bad_swing_ids = [r['ID'] for r in tilt_swing_results if r.get(
            'SwingCheck') in ['Exceeded', 'Seriously Exceeded']]
        bad_ids = sorted(set(bad_tilt_ids + bad_swing_ids))
        f.write(
            f"不合格照片编号(倾斜角>12°或旋偏角>15°):{', '.join(map(str, bad_ids)) if bad_ids else '无'}\n")
        f.write("-" * 40 + "\n")
        f.write("详细数据\n")
        f.write("-" * 40 + "\n")
        for i, res in enumerate(results, 1):
            f.write(f"\n照片 {i}: {res.get('file_name', '未知')}\n")
            f.write(f"文件路径: {res.get('file_path', '未知')}\n")
            f.write(f"文件大小: {res.get('file_size', '未知')} 字节\n")
            f.write(f"拍摄/提取时间: {res.get('extraction_time', '未知')}\n")
            f.write(f"清晰度: {sharpness}\n")
            if 'error' in res:
                f.write(f"状态: {res['error']}\n")
            else:
                if 'Orientation' in res:
                    f.write(
                        f"  图像方向: {res['Orientation']} - {res.get('Orientation_Description', '未知')}\n")
                if 'GPSCoord' in res:
                    f.write(f"  GPS坐标: {res['GPSCoord']}\n")
                if 'FocalLength' in res:
                    f.write(f"  焦距: {res['FocalLength']} mm\n")
                if 'ImageWidth' in res and 'ImageHeight' in res:
                    f.write(
                        f"  图像尺寸: {res['ImageWidth']} x {res['ImageHeight']} 像素\n")
                if 'SensorWidth' in res:
                    f.write(f"  传感器宽度: {res['SensorWidth']} mm\n")
                if 'attitude_data' in res:
                    f.write("  姿态数据:\n")
                    for key, value in res['attitude_data'].items():
                        f.write(f"    {key}: {value}\n")

                # 添加姿态角分析结果
                if i <= len(tilt_swing_results):
                    ts = tilt_swing_results[i-1]
                    f.write(
                        f"  倾斜角: {ts['TiltAngle(°)']:.2f}° ({ts['TiltCheck']})\n")
                    f.write(
                        f"  旋偏角: {ts['SwingAngle(°)']:.2f}° ({ts['SwingCheck']})\n")

            f.write("-" * 40 + "\n")

    logger.info(f"报告已保存至: {output_path}")
