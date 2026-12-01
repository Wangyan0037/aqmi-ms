r"""航向/旁向重叠度几何分析(基于照片 EXIF/XMP, 不依赖 Metashape)。

原理:
  足迹 = 航高 × 传感器边长 ÷ 焦距  (M3M RGB 默认 17.3×13.0mm, 焦距 12.29mm)
  航向重叠 = 1 − 同航线相邻片间距 ÷ 沿航向足迹(传感器短边)
  旁向重叠 = 1 − 相邻航线垂直间距 ÷ 垂直航向足迹(传感器长边)
  航线分割: 按拍摄时序检测转弯(弦方位角相对当前航线方向偏转超阈值),
  转弯照片本身(位移≈0 或方向杂乱)不参与重叠统计 —— 用 v 值聚类会被
  转弯照片"架桥"导致双航线被并成一条(实测踩坑), 时序法更可靠。

用法:
  python tests/check_overlap.py <照片文件夹>
  python tests/check_overlap.py <文件夹> --sensor 17.3,13.0,12.29
"""
import argparse
import glob
import math
import os

import pyexiv2

DEFAULT_SENSOR_W_MM, DEFAULT_SENSOR_H_MM, DEFAULT_F_MM = 17.3, 13.0, 12.29


def read_photo(path):
    img = pyexiv2.Image(path)
    exif, xmp = img.read_exif(), img.read_xmp()
    img.close()

    def rat(s):
        n, d = s.split("/")
        return float(n) / float(d)

    def gps(tag):
        p1, p2, p3 = exif[tag].split()
        return rat(p1) + rat(p2) / 60 + rat(p3) / 3600

    alt_raw = xmp.get("Xmp.drone-dji.RelativeAltitude",
                      xmp.get("Xmp.drone-dji.AbsoluteAltitude", "0"))
    return {
        "name": os.path.basename(path),
        "lat": gps("Exif.GPSInfo.GPSLatitude"),
        "lon": gps("Exif.GPSInfo.GPSLongitude"),
        "alt": float(str(alt_raw).replace("+", "")),
    }


def main():
    parser = argparse.ArgumentParser(description="航向/旁向重叠度几何分析")
    parser.add_argument("folder", help="照片文件夹(自动选 *_D.JPG)")
    parser.add_argument("--sensor", default=None,
                        help="传感器参数毫米: 宽,高,焦距 (默认 M3M RGB 17.3,13.0,12.29)")
    parser.add_argument("--turn-deg", type=float, default=45.0,
                        help="转弯判定阈值: 弦方位偏转角(默认45)")
    args = parser.parse_args()

    sw, sh, f = (map(float, args.sensor.split(",")) if args.sensor
                 else (DEFAULT_SENSOR_W_MM, DEFAULT_SENSOR_H_MM, DEFAULT_F_MM))

    files = sorted(glob.glob(os.path.join(args.folder, "*_D.JPG")))
    if not files:
        raise SystemExit(f"未找到 *_D.JPG: {args.folder}")
    photos = [read_photo(p) for p in files]   # 文件名含时间戳, sorted=拍摄顺序

    lat0 = sum(p["lat"] for p in photos) / len(photos)
    kx = 111320.0 * math.cos(math.radians(lat0))
    lon_min = min(p["lon"] for p in photos)
    lat_min = min(p["lat"] for p in photos)
    for p in photos:
        p["x"] = (p["lon"] - lon_min) * kx
        p["y"] = (p["lat"] - lat_min) * 111320.0

    alts = [p["alt"] for p in photos]
    h = sum(alts) / len(alts)
    foot_cross = h * sw / f   # 垂直航向扫宽(传感器长边)
    foot_along = h * sh / f   # 沿航向(传感器短边)
    print(f"照片 {len(photos)} 张 | 实测平均航高 {h:.1f} m (min {min(alts):.1f} / max {max(alts):.1f})")
    print(f"足迹: 垂直航向 {foot_cross:.1f} m × 沿航向 {foot_along:.1f} m | GSD≈{h*sw/(f*5280)*100:.2f} cm/px\n")

    def azim(a, b):
        return math.degrees(math.atan2(b["x"] - a["x"], b["y"] - a["y"]))

    # ---- 时序转弯检测: 用 i-1→i+1 弦方位代表 i 时刻的运动方向 ----
    def ang_diff(a, b):
        d = (b - a + 180) % 360 - 180
        return d

    lines, cur = [], [photos[0]]
    line_az = None
    for i in range(1, len(photos) - 1):
        chord_az = azim(photos[i - 1], photos[i + 1])
        step = math.hypot(photos[i + 1]["x"] - photos[i - 1]["x"],
                          photos[i + 1]["y"] - photos[i - 1]["y"])
        if step < 1.0:      # 悬停连拍, 归入当前线
            cur.append(photos[i])
            continue
        if line_az is None:
            line_az = chord_az
        if abs(ang_diff(chord_az, line_az)) > args.turn_deg:
            lines.append((line_az, cur))
            cur = [photos[i]]
            line_az = None
        else:
            cur.append(photos[i])
            # 平滑更新航线方向
            line_az = line_az + 0.2 * ang_diff(line_az, chord_az)
    cur.append(photos[-1])
    lines.append((line_az if line_az is not None else 0.0, cur))

    # ---- 每条航线: 航向重叠 ----
    all_fwd = []
    print(f"识别出 {len(lines)} 条航线段(时序转弯分割):")
    kept_lines = []
    for idx, (az, line) in enumerate(lines, 1):
        if len(line) < 3:
            print(f"  航线{idx}: {len(line)} 张(转弯/悬停段, 不计)")
            continue
        ux, uy = math.sin(math.radians(az)), math.cos(math.radians(az))
        # i 兜底: 投影值并列时元组比较会落到 dict 上报 TypeError
        proj = sorted((p["x"] * ux + p["y"] * uy, i, p) for i, p in enumerate(line))
        span = proj[-1][0] - proj[0][0]
        if len(line) < 5 or span < foot_along:   # 太短 = 转弯被误分割出的假航线
            print(f"  航线{idx}: {len(line)} 张, 沿程 {span:.0f}m < 一个足迹(转弯段, 不计)")
            continue
        gaps = [b[0] - a[0] for a, b in zip(proj, proj[1:]) if 0.1 < b[0] - a[0] < foot_along]
        ovs = [1 - g / foot_along for g in gaps]
        all_fwd.extend(ovs)
        cx = sum(p["x"] for p in line) / len(line)
        cy = sum(p["y"] for p in line) / len(line)
        kept_lines.append((az, cx, cy, ux, uy))
        print(f"  航线{idx}: {len(line):3d} 张 | 方位 {az:6.1f}° | 沿程 {span:.0f} m | 片间距均值 "
              f"{(sum(gaps)/len(gaps) if gaps else 0):.1f} m | 航向重叠 "
              f"{(sum(ovs)/len(ovs)*100 if ovs else 0):.1f}%")
    if all_fwd:
        print(f"\n★ 航向重叠度(均值): {sum(all_fwd)/len(all_fwd)*100:.1f}%")

    # ---- 相邻航线垂直间距 → 旁向重叠 ----
    sides = []
    for (az1, x1, y1, ux1, uy1), (az2, x2, y2, ux2, uy2) in zip(kept_lines, kept_lines[1:]):
        # 相邻航线航向可能相反(往返飞行): 先对齐到同一轴向再平均,
        # 否则方向向量互相抵消, "垂直方向"会倒到飞行方向上
        def ang_diff(a, b):
            return (b - a + 180) % 360 - 180
        if abs(ang_diff(az1, az2)) > 90:
            ux2, uy2 = -ux2, -uy2
        mx, my = (ux1 + ux2) / 2, (uy1 + uy2) / 2
        norm = math.hypot(mx, my)
        mx, my = mx / norm, my / norm
        d_perp = abs((x2 - x1) * (-my) + (y2 - y1) * mx)
        ov = max(0.0, 1 - d_perp / foot_cross)
        sides.append(ov)
        print(f"  航线垂直间距 {d_perp:6.1f} m → 旁向重叠 {ov*100:5.1f}%")
    if sides:
        print(f"★ 旁向重叠度(均值): {sum(sides)/len(sides)*100:.1f}%")
    elif len(kept_lines) == 1:
        print("★ 旁向重叠度: 无(单航线架次, 不存在旁向重叠)")


if __name__ == "__main__":
    main()
