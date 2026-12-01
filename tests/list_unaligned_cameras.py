"""List unaligned (failed-to-align) cameras in a Metashape project.

Usage (close the Metashape GUI first, then run):
    metashape.exe -r tests/list_unaligned_cameras.py <project.psx>

Writes a plain-text report (filename + GPS per unaligned camera) next to
the .psx and prints the same summary to the log.
"""
import os
import sys

import Metashape


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("用法: metashape.exe -r list_unaligned_cameras.py <project.psx>")
    psx = sys.argv[1]
    doc = Metashape.Document()
    doc.open(psx)

    lines = []
    for chunk in doc.chunks:
        cameras = list(chunk.cameras)
        unaligned = [c for c in cameras if c.transform is None]
        total = len(cameras)
        ratio = 100.0 * len(unaligned) / total if total else 0.0
        header = (
            f"chunk: {chunk.label}\n"
            f"照片总数: {total}\n"
            f"未对齐: {len(unaligned)} ({ratio:.1f}%)\n"
            + "-" * 60
        )
        lines.append(header)
        print(header)
        for camera in sorted(unaligned, key=lambda c: c.label):
            ref = camera.reference.location
            gps = f"{ref.x:.7f}, {ref.y:.7f}, {ref.z:.2f}" if ref else "无GPS"
            row = f"{camera.label}\t{gps}"
            lines.append(row)
            print(row)

    out_path = os.path.splitext(psx)[0] + "_未对齐照片清单.txt"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"\n清单已保存: {out_path}")


if __name__ == "__main__":
    main()
