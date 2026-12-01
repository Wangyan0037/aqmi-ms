"""在项目 venv 子进程里执行 Python 代码的共用入口.

Metashape 内嵌 Python 缺少 numpy 与 GDAL Python 绑定, 依赖它们的栅格处理
(金字塔等)统一派发到项目 venv 子进程执行; 本模块自身只用标准库, 可在
Metashape 进程内安全 import。
"""

import os
import subprocess


def get_project_root():
    # aqmi/utils/venv_runner.py -> aqmi/utils -> aqmi -> 项目根
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def find_project_venv_python():
    root = get_project_root()
    candidates = [
        os.path.join(root, ".venv", "Scripts", "python.exe"),
        os.path.join(root, ".venv", "bin", "python3"),
        os.path.join(root, ".venv", "bin", "python"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def run_code_in_project_venv(code, purpose):
    """在项目 venv 里执行一段 Python 代码, 转发其 stdout; 失败抛 RuntimeError."""
    python_exe = find_project_venv_python()
    if python_exe is None:
        raise RuntimeError(f"Project venv Python not found; cannot run {purpose}.")

    root = get_project_root()
    env = dict(os.environ)
    # 剥离 Metashape/CLI 注入的 GDAL 覆盖, venv 的 GDAL wheel 自包含
    for key in ("GDAL_DRIVER_PATH", "GDAL_DATA", "PROJ_LIB", "PROJ_DATA"):
        env.pop(key, None)
    # 子进程 stdout 统一 utf-8, 避免管道下中文按 cp936 编出乱码
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        [root] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    result = subprocess.run(
        [python_exe, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        cwd=root,
        env=env,
    )
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    if stdout:
        print(stdout)
    if result.returncode != 0:
        raise RuntimeError(
            stderr or stdout or f"{purpose} venv worker failed ({result.returncode})"
        )
