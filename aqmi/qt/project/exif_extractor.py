import os
import re
from datetime import datetime
from typing import Dict
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS
from aqmi.log import get_logger
from aqmi.qt.project.geo_utils import safe_to_float
from aqmi.utils.image import imread_unicode
import cv2

# 解析exif

logger = get_logger(__name__)


class AttitudeAngleExtractor:
    def __init__(self):
        self.critical_fields = {
            'Orientation': '图像方向/旋转角度',
            'GPSInfo': 'GPS信息',
            'MakerNote': '制造商备注',
            'GPSImgDirection': 'GPS图像方向（航向角）',
        }
        self.stats = {
            'total_photos': 0,
            'photos_with_orientation': 0,
            'photos_with_gps_info': 0,
            'photos_with_attitude': 0,
            'photos_without_attitude': 0,
            'field_availability': {}
        }
        for k in self.critical_fields.keys():
            self.stats['field_availability'][k] = 0
        self.field_name_map = {
            "Bearing": "航向角",
            "Orientation": "图像方向",
            "FlightRollDegree": "飞行器横滚角",
            "FlightPitchDegree": "飞行器俯仰角",
            "FlightYawDegree": "飞行器偏航角",
            "GimbalRollDegree": "云台横滚角",
            "GimbalPitchDegree": "云台俯仰角",
            "GimbalYawDegree": "云台偏航角",
            "AbsoluteAltitude": "绝对高度",
            "RelativeAltitude": "相对高度",
            "RelativeAltitude_value": "相对高度数值"
        }

    def extract_attitude_from_exif(self, image_path: str) -> Dict:
        """提取每张照片：GPS、相机参数、DJI XMP 姿态、相对高度"""
        try:
            with Image.open(image_path) as img:
                exif_data = img._getexif()
                if not exif_data:
                    return {'error': '无EXIF数据'}

                info = {
                    'file_path': image_path,
                    'file_name': os.path.basename(image_path),
                    'file_size': os.path.getsize(image_path),
                    'extraction_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                }

                # 图片像素尺寸
                try:
                    info['ImageWidth'], info['ImageHeight'] = img.size
                except Exception:
                    pass

                # Orientation
                orientation_value = self._get_field_value(
                    exif_data, 'Orientation')
                if orientation_value is not None:
                    info['Orientation'] = orientation_value
                    info['Orientation_Description'] = self._interpret_orientation(
                        orientation_value)
                    self.stats['field_availability']['Orientation'] += 1
                    self.stats['photos_with_orientation'] += 1

                # 提取 GPS
                gps_info = self._extract_gps_attitude(exif_data)
                if gps_info:
                    info.update(gps_info)
                    self.stats['photos_with_gps_info'] += 1

                # 焦距（FocalLength）
                fl = self._get_field_value(exif_data, 'FocalLength')
                flf = safe_to_float(fl)
                if flf is not None:
                    info['FocalLength'] = float(flf)  # mm

                # 相机型号 -> 尝试查表获得 SensorWidth
                model = self._get_field_value(exif_data, 'Model')
                if model:
                    info['CameraModel'] = model
                    self.stats['camera_models'] = self.stats.get(
                        'camera_models', {})
                    self.stats['camera_models'][model] = self.stats['camera_models'].get(
                        model, 0) + 1
                    # print("相机型号"+model)
                    # 简单查表（可扩展）
                    sensor_table = {
                        "FC6310": 13.2,   # Phantom 4 Pro
                        "FC220": 6.3,     # Mavic Pro
                        "FC6310S": 13.2,  # Phantom 4 Pro V2
                        "FC6520": 23.5,   # X5S
                        "M4E": 17.3
                    }
                    for key, val in sensor_table.items():
                        if key in str(model):
                            info['SensorWidth'] = val
                            break

                # DJI XMP: 提取姿态 + RelativeAltitude（优先）
                xmp = self._extract_dji_xmp_attitude(image_path)
                if xmp:
                    info['飞行姿态数据'] = xmp
                    # 如果 XMP 有数值高度（RelativeAltitude），把数值保存为可计算的 float（m）
                    rel = xmp.get('RelativeAltitude_value')
                    if rel is not None:
                        info['RelativeAltitude'] = rel
                    self.stats['photos_with_attitude'] += 1
                 # === 新增：清晰度检测===
                try:
                    # 转为 OpenCV 格式
                    img_cv = imread_unicode(image_path)
                    if img_cv is None:
                        raise ValueError("无法读取图像")
                    gray = cv2.cvtColor(img_cv, cv2.COLOR_BGR2GRAY)
                    fm = cv2.Laplacian(gray, cv2.CV_64F).var()
                    info['Sharpness'] = round(fm, 2)
                except Exception as e:
                    info['Sharpness'] = None
                    logger.error(f"清晰度检测失败 {image_path}: {e}")

                return info
        except Exception as e:
            return {'error': f'提取失败: {str(e)}'}

    def _get_field_value(self, exif_data: Dict, field_name: str):
        for tag_id, value in exif_data.items():
            tag_name = TAGS.get(tag_id, '')
            if tag_name == field_name:
                return value
        return None

    def _interpret_orientation(self, v):
        m = {1: '正常 (0°)', 3: '旋转180°', 6: '顺时针90°', 8: '逆时针90°'}
        return m.get(v, str(v))

    def _extract_gps_attitude(self, exif_data: Dict) -> Dict:
        gps_info = {}
        for tag_id, value in exif_data.items():
            tag_name = TAGS.get(tag_id, '')
            if tag_name == 'GPSInfo':
                lat = None
                lon = None
                for gps_tag_id, gps_value in value.items():
                    gps_tag_name = GPSTAGS.get(gps_tag_id, f'GPS_{gps_tag_id}')
                    if gps_tag_name == 'GPSLatitude':
                        lat = self._convert_gps(gps_value)
                    elif gps_tag_name == 'GPSLatitudeRef' and lat is not None:
                        if gps_value != 'N':
                            lat = -lat
                    elif gps_tag_name == 'GPSLongitude':
                        lon = self._convert_gps(gps_value)
                    elif gps_tag_name == 'GPSLongitudeRef' and lon is not None:
                        if gps_value != 'E':
                            lon = -lon
                    elif 'imgdirection' in gps_tag_name.lower():
                        gps_info['GPSImgDirection'] = safe_to_float(gps_value)
                    # 兜底记录原始GPS子字段
                    gps_info[f'GPS_{gps_tag_name}'] = gps_value
                if lat is not None and lon is not None:
                    gps_info['GPSCoord'] = (lat, lon)
        return gps_info

    def _convert_gps(self, value):
        """
        兼容 IFDRational / tuple / list / float
        value 常见形式： (IFDRational, IFDRational, IFDRational) 或 ((num,den),(num,den),(num,den))
        """
        try:
            if not value:
                return None
            d, m, s = value

            def to_float(x):
                if hasattr(x, 'numerator') and hasattr(x, 'denominator'):
                    return float(x.numerator) / float(x.denominator)
                if isinstance(x, (tuple, list)) and len(x) == 2:
                    return float(x[0]) / float(x[1])
                return float(x)
            df = to_float(d)
            mf = to_float(m)
            sf = to_float(s)
            return df + mf / 60.0 + sf / 3600.0
        except Exception:
            # 如果 value 本身就是一个数
            try:
                return float(value)
            except Exception:
                return None

    def _extract_dji_xmp_attitude(self, image_path: str) -> Dict:
        """
        使用 pyexiv2 读取 XMP 字段（DJI 命名空间），并返回字典。
        同时会把 RelativeAltitude_value 以 float 存入（用于计算 GSD）
        """
        result = {}
        try:
            from pyexiv2 import Image as PyexivImage
            with PyexivImage(image_path) as img:
                xmp = img.read_xmp() or {}
            # 关心字段
            mapping = {
                'Xmp.drone-dji.FlightRollDegree': 'FlightRollDegree',
                'Xmp.drone-dji.FlightPitchDegree': 'FlightPitchDegree',
                'Xmp.drone-dji.FlightYawDegree': 'FlightYawDegree',
                'Xmp.drone-dji.GimbalRollDegree': 'GimbalRollDegree',
                'Xmp.drone-dji.GimbalPitchDegree': 'GimbalPitchDegree',
                'Xmp.drone-dji.GimbalYawDegree': 'GimbalYawDegree',
                'Xmp.drone-dji.AbsoluteAltitude': 'AbsoluteAltitude',
                'Xmp.drone-dji.RelativeAltitude': 'RelativeAltitude',
            }
            for k, name in mapping.items():
                v = xmp.get(k)
                if v is not None:
                    # 尝试解析为数值
                    cleaned = re.sub(r'[^\d\.\+\-eE]', '', str(v))
                    try:
                        fv = float(cleaned)
                        result[name] = fv
                        # 额外保存相应的可计算字段名
                        if name == 'RelativeAltitude':
                            result['RelativeAltitude_value'] = fv
                    except Exception:
                        result[name] = str(v)
        except Exception as e:
            result['解析错误'] = f'pyexiv2读取失败: {str(e)}'
        return result
