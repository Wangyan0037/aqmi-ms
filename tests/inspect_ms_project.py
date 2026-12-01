"""Inspect a saved multispectral Metashape project (read-only).

Usage:
    metashape.exe -r tests/inspect_ms_project.py <project.psx>

Prints chunk contents (cameras, tie points, depth maps, dense cloud, DEM,
orthomosaic size/resolution) so a failed run can be resumed safely.
"""

import os
import sys

import Metashape


def describe(value):
    return "有" if value else "无"


def main():
    if len(sys.argv) < 2:
        print("用法: metashape.exe -r tests/inspect_ms_project.py <project.psx>")
        sys.exit(2)

    project_path = sys.argv[1]
    if not os.path.exists(project_path):
        print(f"工程不存在: {project_path}")
        sys.exit(2)

    doc = Metashape.Document()
    doc.open(project_path, read_only=True)
    print(f"已打开工程: {project_path}")
    print(f"chunk 数量: {len(doc.chunks)}")

    for i, chunk in enumerate(doc.chunks):
        ortho = getattr(chunk, "orthomosaic", None)
        print(f"\n[chunk {i}] label={chunk.label!r}")
        print(f"  照片: {len(chunk.cameras)}")
        print(f"  连接点: {describe(chunk.tie_points)}")
        print(f"  深度图: {describe(chunk.depth_maps)}")
        print(f"  密集点云: {describe(chunk.point_cloud)}")
        if chunk.point_cloud:
            try:
                print(f"  点云点数: {chunk.point_cloud.point_count:,}")
            except Exception:
                pass
        print(f"  DEM: {describe(chunk.elevation)}")
        print(f"  正射影像: {describe(ortho)}")
        if not ortho:
            continue

        width = getattr(ortho, "width", None)
        height = getattr(ortho, "height", None)
        resolution = getattr(ortho, "resolution", None)
        print(f"  正射尺寸: {width} x {height}")
        print(f"  正射分辨率: {resolution}")

        if width and height:
            pixels = int(width) * int(height)
            for bands, bytes_per_px in ((4, 8), (7, 14), (8, 16)):
                est = pixels * bytes_per_px / (1024 ** 3)
                print(f"  估算导出大小({bands}波段 uint16, 未压缩): {est:.1f} GiB")

    # 用相机GPS经纬度估算真实测区范围（region在地理坐标系下不可靠）
    chunk = doc.chunks[0] if doc.chunks else None
    if chunk is None:
        return
    lats, lons = [], []
    for c in chunk.cameras:
        if c.reference and c.reference.location:
            lats.append(c.reference.location.y)
            lons.append(c.reference.location.x)
    if lats:
        lat_m = (max(lats) - min(lats)) * 111320
        lon_m = (max(lons) - min(lons)) * 111320 * 0.929  # cos(21.9°~31.9°)取中纬
        print(f"\n相机GPS覆盖范围: {len(lats)} 台, "
              f"{lon_m:.0f} x {lat_m:.0f} m (约 {lon_m * lat_m / 1e6:.2f} km²)")
        area = lon_m * lat_m
        for gsd in (0.03, 0.05, 0.08, 0.10, 0.15):
            pixels = area / (gsd * gsd)
            print(f"  GSD {gsd * 100:.0f}cm -> {pixels / 1e9:.2f} Gpx, "
                  f"7波段uint16正射约 {pixels * 14 / (1024 ** 3):.0f} GiB, "
                  f"4波段Float32成品约 {pixels * 16 / (1024 ** 3):.0f} GiB")

    heights = [c.reference.location.z for c in chunk.cameras
               if c.reference and c.reference.location]
    if heights:
        heights.sort()
        mid = heights[len(heights) // 2]
        print(f"\n相机GPS高程中位数: {mid:.2f} m (椭球高, 含地形起伏)")
    for sensor in chunk.sensors:
        pixel_size = getattr(sensor, "pixel_size", None)
        focal = getattr(sensor, "focal_length", None)
        width_px = getattr(sensor, "width", None)
        height_px = getattr(sensor, "height", None)
        print(f"  sensor: {sensor.label!r} {width_px}x{height_px}px, "
              f"pixel_size={pixel_size}, focal={focal}")


if __name__ == "__main__":
    main()
