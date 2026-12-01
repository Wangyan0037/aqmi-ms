import math
from typing import List, Dict

# 倾斜角和旋偏角计算


class TiltSwingAnalyzer:
    @staticmethod
    def calculate_tilt_angle(gimbal_pitch_deg: float, gimbal_roll_deg: float) -> float:
        """
        倾斜角 = arccos(cos(云台俯仰角) * cos(云台侧滚角)) [从弧度转换为度]
        """
        pitch_rad = math.radians(gimbal_pitch_deg)
        roll_rad = math.radians(gimbal_roll_deg)
        cos_tilt = math.cos(pitch_rad) * math.cos(roll_rad)
        cos_tilt = max(-1.0, min(1.0, cos_tilt))
        tilt_rad = math.acos(cos_tilt)
        tilt_deg = math.degrees(tilt_rad)
        return abs(tilt_deg - 90.0)

    @staticmethod
    def calculate_swing_angle(flight_yaw_deg: float, gimbal_yaw_deg: float,
                              gimbal_pitch_deg: float, gimbal_roll_deg: float) -> float:
        """
        旋偏角 = |飞机航向角 (FlightYaw) - 云台航向角 (GimbalYaw)|
        当云台接近垂直向下且横滚角接近180度时应用校正。
                修正:
        当云台 俯仰 ≈ -90° 且 横滚 ≈ 180° 时，DJI 的 GimbalYawDegree 会变为180°
        gy = (GimbalYawDegree+180°)%360°
        """
        def normalize_angle(angle):
            return angle % 360.0

        fy = normalize_angle(flight_yaw_deg)
        gy = normalize_angle(gimbal_yaw_deg)

        if (abs(gimbal_pitch_deg + 90.0) < 15.0) and (abs(normalize_angle(gimbal_roll_deg) - 180.0) < 20.0):
            gy = normalize_angle(gy + 180.0)

        diff = abs(fy - gy)
        swing = min(diff, 360.0 - diff)
        return swing

    def check_tilt_swing_for_photos(self, photos: List[Dict]) -> List[Dict]:
        results = []
        consecutive_high_swing = 0

        for idx, photo in enumerate(photos):
            meta = photo.get('meta', {})
            att_data = meta.get('飞行姿态数据', {})
            # 云台姿态
            g_pitch = att_data.get("GimbalPitchDegree")
            g_roll = att_data.get("GimbalRollDegree")
            g_yaw = att_data.get("GimbalYawDegree")
            # 飞机航向
            f_yaw = att_data.get("FlightYawDegree")

            tilt = None
            swing = None
            tilt_status = "N/A"
            swing_status = "N/A"

            if g_pitch is not None and g_roll is not None:
                try:
                    tilt = self.calculate_tilt_angle(
                        float(g_pitch), float(g_roll))
                    tilt_status = "超标" if tilt > 12.0 else "正常"
                except (TypeError, ValueError):
                    pass

            if f_yaw is not None and g_yaw is not None:
                try:
                    swing = self.calculate_swing_angle(float(f_yaw), float(g_yaw),
                                                       float(
                                                           g_pitch) if g_pitch is not None else 0.0,
                                                       float(g_roll) if g_roll is not None else 0.0)
                    if swing > 25.0:
                        swing_status = "严重超标"
                        consecutive_high_swing += 1
                    elif swing > 15.0:
                        swing_status = "超标"
                        consecutive_high_swing = 0
                    else:
                        swing_status = "正常"
                        consecutive_high_swing = 0
                except (TypeError, ValueError):
                    pass
            else:
                consecutive_high_swing = 0

            photo_result = {
                'ID': idx + 1,
                'TiltAngle(°)': round(tilt, 2) if tilt is not None else None,
                'SwingAngle(°)': round(swing, 2) if swing is not None else None,
                'TiltCheck': tilt_status,
                'SwingCheck': swing_status,
            }
            results.append(photo_result)

            if consecutive_high_swing >= 3:
                results.append({"Warning": f" 连续3张照片旋偏角>25°，从第{idx-1}张开始"})
                consecutive_high_swing = 0

        return results
