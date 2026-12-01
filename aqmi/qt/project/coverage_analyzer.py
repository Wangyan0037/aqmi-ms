import math
from typing import List, Dict, Tuple, Set
from aqmi.qt.project.geo_utils import latlon_to_meters


class CoverageAnalyzer:
    """
    基于光栅化近似的覆盖分析器。
    """

    def __init__(self, grid_resolution_m: float = 20.0):
        """
        初始化网格分辨率（单位：米）。
        """
        self.grid_resolution_m = grid_resolution_m

    def calculate_coverage(self, photos: List[Dict]) -> float:
        """
        计算所有照片足迹的大致覆盖范围。
        基于度量坐标系中的光栅化方法。
        """
        if not photos:
            return 0.0

        footprints = []
        ref_point = photos[0]['latlon']

        for photo in photos:
            if not all([photo.get('foot_length'), photo.get('foot_width'), photo.get('latlon')]):
                continue
            lat, lon = photo['latlon']
            foot_length = photo['foot_length']
            foot_width = photo['foot_width']

            dx, dy = latlon_to_meters(lat, lon, ref_point)

            half_length = foot_length / 2.0
            half_width = foot_width / 2.0
            min_x = dx - half_width
            max_x = dx + half_width
            min_y = dy - half_length
            max_y = dy + half_length

            footprints.append((min_x, min_y, max_x, max_y))

        if not footprints:
            return 0.0

        all_min_x = min(f[0] for f in footprints)
        all_min_y = min(f[1] for f in footprints)
        all_max_x = max(f[2] for f in footprints)
        all_max_y = max(f[3] for f in footprints)

        grid_size = self.grid_resolution_m
        num_cols = int(math.ceil((all_max_x - all_min_x) / grid_size))
        num_rows = int(math.ceil((all_max_y - all_min_y) / grid_size))

        if num_cols <= 0 or num_rows <= 0:
            return 0.0

        covered_cells: Set[Tuple[int, int]] = set()

        for footprint in footprints:
            min_x, min_y, max_x, max_y = footprint
            start_col = max(0, int((min_x - all_min_x) / grid_size))
            end_col = min(num_cols - 1, int((max_x - all_min_x) / grid_size))
            start_row = max(0, int((min_y - all_min_y) / grid_size))
            end_row = min(num_rows - 1, int((max_y - all_min_y) / grid_size))

            for col in range(start_col, end_col + 1):
                for row in range(start_row, end_row + 1):
                    covered_cells.add((col, row))

        total_cells = num_cols * num_rows
        coverage_ratio = len(covered_cells) / \
            total_cells if total_cells > 0 else 0.0
        return coverage_ratio
