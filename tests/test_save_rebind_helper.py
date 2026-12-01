# -*- coding: utf-8 -*-
"""端到端验证两条管线中的 save_project_rebind_chunk 辅助函数.

在 metashape.exe 内导入真实的管线模块, 用最小工程模拟
"保存 -> 继续处理 -> 再保存 -> 重新打开" 流程, 确认修改能落盘.
"""
import os
import sys

# 仓库根由文件位置推导, 避免硬编码单机路径在仓库迁移后失效
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO_ROOT, "aqmi", "joint"))
sys.path.insert(0, os.path.join(REPO_ROOT, "aqmi_ms", "joint"))

import Metashape

TEST_DIR = r"G:\无人机数据\20260915\output\_save_rebind_test"


def check(module, project_path, tag):
    if os.path.exists(project_path):
        os.remove(project_path)
    doc = Metashape.Document()
    chunk = doc.addChunk()
    chunk.label = tag + "_pre"
    chunk.addCamera()

    chunk = module.save_project_rebind_chunk(doc, chunk, project_path)
    chunk.label = tag + "_post"
    chunk = module.save_project_rebind_chunk(doc, chunk, project_path)

    verify = Metashape.Document()
    verify.open(project_path)
    label = verify.chunks[0].label
    ok = label == tag + "_post"
    print(f"[{module.__name__}] reopened={label!r} -> "
          f"{'PASS' if ok else 'FAIL'}")
    return ok


def main():
    os.makedirs(TEST_DIR, exist_ok=True)
    import pipeline_noninteract as rgb
    import pipeline_noninteract as ms  # aqmi_ms/joint 在 sys.path 更靠前

    # aqmi/joint 与 aqmi_ms/joint 同名模块冲突, 分开验证
    results = []
    results.append(check(rgb, os.path.join(TEST_DIR, "rgb.psx"), "rgb"))
    del sys.modules["pipeline_noninteract"]
    sys.path.remove(os.path.join(REPO_ROOT, "aqmi", "joint"))
    import importlib
    import pipeline_noninteract as ms2
    results.append(check(ms2, os.path.join(TEST_DIR, "ms.psx"), "ms"))

    print("RESULT:", "ALL-PASS" if all(results) else "FAILED")


main()
