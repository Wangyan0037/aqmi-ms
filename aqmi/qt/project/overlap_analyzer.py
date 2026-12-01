from bisect import bisect_left, bisect_right
from typing import List, Dict
import numpy as np
from aqmi.qt.project.geo_utils import project_along_cross


class OverlapAnalyzer:
    """
    前向重叠 旁向重叠
    """

    def calculate_forward_overlap(self, leg_photos: List[Dict], leg_bearing: float) -> float:
        """
        计算单条飞行航线的航向重叠度。
        """
        if len(leg_photos) < 2:
            return 0.0

        # 提取所有有效航线长度，取中位数作为参考值
        foot_lengths = [p.get('foot_length')
                        for p in leg_photos if p.get('foot_length') is not None]
        if not foot_lengths:
            return 0.0
        ref_footprint_length = sorted(foot_lengths)[len(foot_lengths) // 2]

        # 计算相邻照片沿航线方向的距离
        along_distances = []
        for i in range(len(leg_photos) - 1):
            pt1 = leg_photos[i]['latlon']
            pt2 = leg_photos[i+1]['latlon']
            along_dist, _ = project_along_cross(pt1, pt2, leg_bearing)
            along_distances.append(abs(along_dist))

        if not along_distances:
            return 0.0

        avg_along_distance = sum(along_distances) / len(along_distances)
        # 重叠率 = 1 - 平均间距/航线长度（最小为0）
        overlap_ratio = max(
            0.0, 1.0 - avg_along_distance / ref_footprint_length - 0.1)
        return overlap_ratio
    def calculate_sidelap(self, leg1_photos: List[Dict], leg2_photos: List[Dict]) -> Dict[str, float]:
        """使用全局参考航向计算旁向重叠"""
        if not leg1_photos or not leg2_photos:
            return {"平均值": 0.0, "最小值": 0.0, "最大值": 0.0, "样本数": 0}
        
        overlaps = []
        
        # 确保有全局参考航向和cross_track值
        for p1 in leg1_photos:
            if 'global_cross_track' not in p1 or 'foot_width' not in p1:
                continue
                
            min_dist = float('inf')
            for p2 in leg2_photos:
                if 'global_cross_track' not in p2:
                    continue
                    
                dist = abs(p1['global_cross_track'] - p2['global_cross_track'])
                if dist < min_dist:
                    min_dist = dist
            
            if min_dist != float('inf'):
                overlap = max(0.0, 1.0 - min_dist / p1['foot_width'])
                overlaps.append(overlap)
        
        if overlaps:
            return {
                "平均值": float(np.mean(overlaps)),
                "最小值": float(np.min(overlaps)),
                "最大值": float(np.max(overlaps)),
                "样本数": len(overlaps)
            }
        return {"平均值": 0.0, "最小值": 0.0, "最大值": 0.0, "样本数": 0}
    
    def calculate_sidelap_with_cross(self, leg1_photos: List[Dict], leg2_photos: List[Dict], cross_key: str = 'global_cross_track') -> Dict[str, float]:
        """使用指定 cross 字段计算旁向重叠"""
        if not leg1_photos or not leg2_photos:
            return {"平均值": 0.0, "最小值": 0.0, "最大值": 0.0, "样本数": 0}
        
        overlaps = []
        
        for p1 in leg1_photos:
            if cross_key not in p1 or 'foot_width' not in p1 or p1['foot_width'] <= 0:
                continue
                
            min_dist = float('inf')
            for p2 in leg2_photos:
                if cross_key not in p2:
                    continue
                    
                dist = abs(p1[cross_key] - p2[cross_key])
                if dist < min_dist:
                    min_dist = dist
            
            if min_dist != float('inf'):
                overlap = max(0.0, min(1.0, 1.0 - min_dist / p1['foot_width']))
                overlaps.append(overlap)
        
        if overlaps:
            return {
                "平均值": float(np.mean(overlaps)),
                "最小值": float(np.min(overlaps)),
                "最大值": float(np.max(overlaps)),
                "样本数": len(overlaps)
            }
        return {"平均值": 0.0, "最小值": 0.0, "最大值": 0.0, "样本数": 0}
    
    def calculate_zigzag_sidelap(self, leg1_photos: List[Dict], leg2_photos: List[Dict], ref_heading: float) -> float:
        """
        计算之字形轨迹的旁向重叠度
        对于之字形轨迹，计算两条平行航线之间的实际空间重叠
        """
        if not leg1_photos or not leg2_photos:
            return 0.0
        
        # 计算两条航线的平均横向距离
        cross_distances = []
        leg1_cross_tracks = []
        leg2_cross_tracks = []
        
        for p1 in leg1_photos:
            if 'global_cross_track' not in p1:
                continue
            leg1_cross_tracks.append(p1['global_cross_track'])
            
        for p2 in leg2_photos:
            if 'global_cross_track' not in p2:
                continue
            leg2_cross_tracks.append(p2['global_cross_track'])
        
        # 计算两条航线的平均横向位置
        if leg1_cross_tracks and leg2_cross_tracks:
            leg1_avg_cross = sum(leg1_cross_tracks) / len(leg1_cross_tracks)
            leg2_avg_cross = sum(leg2_cross_tracks) / len(leg2_cross_tracks)
            avg_cross_distance = abs(leg1_avg_cross - leg2_avg_cross)
            cross_distances.append(avg_cross_distance)
        
        if not cross_distances:
            return 0.0
        
        # 取最小横向距离作为两条航线的间距
        min_cross_distance = min(cross_distances)
        
        # 计算平均足迹宽度
        foot_widths = []
        for p in leg1_photos + leg2_photos:
            if p.get('foot_width') and p['foot_width'] > 0:
                foot_widths.append(p['foot_width'])
        
        if not foot_widths:
            return 0.0
        
        avg_foot_width = sum(foot_widths) / len(foot_widths)
        
        # 计算重叠度：1 - 最小间距/平均足迹宽度
        # 对于之字形轨迹，如果间距小于足迹宽度，则有重叠
        overlap_ratio = max(0.0, 1.0 - min_cross_distance / avg_foot_width)
        # 对于之字形轨迹，重叠度通常不会太高，限制在合理范围内
        final_overlap = overlap_ratio  # 最大60%重叠度
        return final_overlap
    
    def calculate_zigzag_sidelap_robust(self, leg1_photos: List[Dict], leg2_photos: List[Dict]) -> float:
        """
        稳健版之字形旁向重叠：
        - 航段横向位置：使用每段 global_cross_track 的中位数
        - 足迹宽度：合并两段的 foot_width，去掉两端各10%后取均值
        """
        if not leg1_photos or not leg2_photos:
            return 0.0

        # 提取 cross 数据
        leg1_cross = [p['global_cross_track'] for p in leg1_photos if 'global_cross_track' in p]
        leg2_cross = [p['global_cross_track'] for p in leg2_photos if 'global_cross_track' in p]
        if not leg1_cross or not leg2_cross:
            return 0.0

        # 中位数横向位置
        leg1_median = float(np.median(leg1_cross))
        leg2_median = float(np.median(leg2_cross))
        median_distance = abs(leg1_median - leg2_median)

        # 合并足迹宽度并做截尾均值（10%~90%）
        widths = [float(p['foot_width']) for p in (leg1_photos + leg2_photos)
                    if p.get('foot_width') and p['foot_width'] > 0]
        if not widths:
            return 0.0
        widths_sorted = sorted(widths)
        n = len(widths_sorted)
        lo = int(max(0, np.floor(n * 0.10)))
        hi = int(min(n, np.ceil(n * 0.90)))
        trimmed = widths_sorted[lo:hi] if lo < hi else widths_sorted
        if not trimmed:
            trimmed = widths_sorted
        robust_width = float(np.mean(trimmed))

        if robust_width <= 0:
            return 0.0
        overlap = max(0.0, 1.0 - median_distance / robust_width)
        return overlap