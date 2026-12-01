from typing import List, Dict, Tuple
import cv2
from aqmi.log import get_logger
from aqmi.qt.project.geo_utils import haversine_m, bearing_deg, angle_diff, project_along_cross
from aqmi.utils.image import imread_unicode


logger = get_logger(__name__)


class FlightPathAnalyzer:
    """
    飞行路径分析器（路径弯曲度、按航向分段、图像清晰度）
    """

    def __init__(self, heading_change_threshold_deg: float = 30.0):
        """
        初始化航向变化阈值（单位：度），用于划分飞行段。
        """
        self.heading_change_threshold = heading_change_threshold_deg
        self.ref_point = None
        self.ref_heading = None

    def calculate_path_curvature(self, points: List[Tuple[float, float]]) -> float:
        """
        计算连续点路径的弯曲度（总路径长度 / 起终点直线距离）。
        弯曲度越大，说明路径越曲折。
        """
        if len(points) < 2:
            return 0.0

        total_length = 0.0
        for i in range(len(points) - 1):
            total_length += haversine_m(points[i], points[i+1])

        direct_length = haversine_m(points[0], points[-1])

        if direct_length == 0:
            return 0.0
        return total_length / direct_length

    def split_into_legs_by_heading(self, photos: List[Dict]) -> List[Dict]:
        """
        根据相邻照片之间的航向变化，将飞行路径划分为多个飞行段（航段）。
        """
        if len(photos) < 2:
            return []
            # 设置参考点和参考航向
        self.ref_point = photos[0]['latlon']
        self.ref_heading = bearing_deg(
            photos[0]['latlon'], photos[1]['latlon'])
        # 为每张照片计算cross_track
        for photo in photos:
            _, cross = project_along_cross(
                self.ref_point, photo['latlon'], self.ref_heading
            )
            photo['cross_track'] = cross
        # 计算每对相邻照片之间的航向角
        bearings = []
        for i in range(len(photos) - 1):
            bearing = bearing_deg(photos[i]['latlon'], photos[i+1]['latlon'])
            bearings.append(bearing)

        legs = []
        current_start_index = 0
        current_heading = bearings[0]

        # 根据航向变化阈值划分航段
        for i in range(1, len(bearings)):
            if abs(angle_diff(bearings[i], current_heading)) > self.heading_change_threshold:
                leg = {
                    '起始索引': current_start_index,
                    '结束索引': i,
                    '航向角': current_heading
                }
                legs.append(leg)
                current_start_index = i
                current_heading = bearings[i]

        # 添加最后一个航段
        leg = {
            '起始索引': current_start_index,
            '结束索引': len(photos) - 1,
            '航向角': current_heading
        }
        legs.append(leg)

        # 为每个航段计算弯曲度和照片数量
        for leg in legs:
            start_idx = leg['起始索引']
            end_idx = leg['结束索引']
            segment_points = [photos[i]['latlon']
                              for i in range(start_idx, end_idx + 1)]
            leg['弯曲度'] = self.calculate_path_curvature(segment_points)
            leg['照片数量'] = end_idx - start_idx + 1

        return legs

    @staticmethod
    def calculate_sharpness(image_path: str) -> float:
        """
        使用拉普拉斯方差法计算图像清晰度。
        值越大表示图像越清晰。
        """
        try:
            image = imread_unicode(image_path)
            if image is None:
                return 0.0
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            laplacian_var = cv2.Laplacian(gray, cv2.CV_64F).var()
            return laplacian_var
        except Exception as e:
            logger.error(f"清晰度计算失败（{image_path}）: {e}")
            return 0.0
