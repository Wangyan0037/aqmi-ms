"""Metashape 内部处理日志的行级过滤器.

Metashape 2.x 的 Python API 已无 Settings.verbose 开关, 且内部日志与脚本
print 共用 stdout, 进程内无法抑制; 因此由启动器的输出读取线程调用本模块
做行级过滤——全量行写入日志文件, 控制台只回显有效行。
含错误/警告关键字的行永远回显, 防止误滤故障信息。
"""

import re

# 命中即永远回显的行
_PROTECT_RE = re.compile(r"ERROR|失败|警告|Warning|错误|✓", re.I)

# Metashape 内部逐相机/加载/保存等刷屏行的行首签名
_SPAM_RES = tuple(re.compile(p) for p in (
    r"^\[GPU",
    r"^Peak VRAM usage",
    r"^Camera \d+ ",
    r"^adjusting: ",
    r"^entities: ",
    r"^adding \d+ points",
    r"^point variance: ",
    r"sigma filtering",
    r"^pair \d+ and \d+: ",
    r"^filtered \d+ out of \d+ matches",
    r"^matches .* in \d",
    r"^setting point indices",
    r"^(loaded|saved)\b",
    r"^(SaveProject|LoadProject): ",
    r"^(done|finished) in ",
    r"^points detected in",
    r"^lm optimize: ",
    r"^(sorting tie points|tie points loaded)",
    r"^cameras (data loaded|graph built|info prepared|partitioned|images prepared)",
    r"^filtering neighbors",
    r"^avg neighbors",
    r"^limiting neighbors",
    r"^neighbors number",
    r"^Partitioning \d+ cameras",
    r"^number of mini clusters",
    r"^\d+ groups: avg",
    r"^max_(ref|neighb|total)=",
    r"^already partitioned",
    r"^group \d+/\d+: ",
    r"^(Found|Using) .*GPUs? in",
    r"^Using device",
    r"^  driver/runtime CUDA",
    r"^  max work ",
    r"^  - ",
    r"^(scheduled|groups:) ",
    r"^\d+ of \d+ used \(",
    r"^processing (matches|block)",
    r"^selecting camera groups",
    r"^n groups: ",
    r"^evaluating initial pair",
    r"^initial pair ",
    r"^additional pairs considered",
    r"^optimizing initial pair",
    r"^default pair score:",
    r"^optimal pair not found",
    r"^removed \d+ (multiple indices|tracks)",
    r"^selected \d+ tracks",
    r"^generated \d+ tie points",
    r"^calculating match counts",
    r"^overlapping groups selected",
    r"^\d+ blocks?: ",
    r"^block[_a-z]*: ",
    r"^final block size",
    r"^coordinates applied",
    r"^tracks initialized",
    r"^tile \d+-\d+ done",
    r"^selected \d+ tiles",
    r"^\d+ of \d+ processed in",
    r"^partition updated",
    r"^boundaries extracted",
    r"^\d+ images blended",
    r"^orthomosaic updated",
    r"^Depth reconstruction devices performance",
    r"^ +-\s*\d+% +done by",
    r"^Summary time:",
    r"^\d+ depth maps ",
    r"^expected depth maps size",
    r"^pre-unpacking depth maps",
    r"^\d+ depth maps pre-loaded",
    r"^expected peak VRAM",
    r"^\d+ x (frame|uint8)",
    r"^images preps ",
    r"^\d+ of \d+ camera \d+",
    r"^generating \d+ x \d+ raster",
    r"^Orthorectifying \d+ images",
    r"^Finished orthorectification in",
    r": \d+x\d+ -> \d+x\d+$",
    r"^Depth maps \d+x",
    r"^(weights|total_pixels)",
))


def is_spam_line(line):
    """判定一行 Metashape 子进程输出是否为内部刷屏行 (True=不回显到控制台)."""
    line = line.rstrip()
    if not line:
        return False
    if _PROTECT_RE.search(line):
        return False
    return any(p.search(line) for p in _SPAM_RES)


def prepare_console_safe_print():
    """让本进程的 stdout/stderr 以 errors='replace' 输出。

    中文 Windows 控制台编码是 GBK, 子进程输出里的 ✓(U+2713) 等字符在 GBK
    中不存在, 直接 print 会抛 UnicodeEncodeError 并杀死输出泵线程——泵线程
    一死, 后续的日志落盘与控制台回显全部中断。reconfigure 后无法编码的
    字符以 ? 显示, 不再中断。
    """
    import sys

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def child_env_utf8():
    """构造子进程环境: 强制其中的 Python(Metashape 内嵌 Python 与 venv worker)
    以 UTF-8 写 stdout/stderr, 与本模块读取端的 utf-8 解码一致。

    未设置时内嵌 Python 在中文 Windows 上默认向管道写 GBK, 被按 UTF-8 解码
    即为终端乱码来源(如 "PHASE 1: 正射处理管线" 显示为乱码)。
    """
    import os

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_metashape_filtered(command, cwd=None, timeout=None, log_path=None, verbose=False):
    """运行 Metashape 子进程: 全量输出写日志文件, 控制台只回显过滤后的行.

    Returns:
        (returncode, log_path)
    Raises:
        subprocess.TimeoutExpired: 超时 (已先 terminate 子进程)
    """
    import subprocess
    import threading

    prepare_console_safe_print()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=child_env_utf8(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        universal_newlines=True,
        encoding="utf-8",
        errors="replace",
    )

    def _pump():
        log_handle = open(log_path, "w", encoding="utf-8") if log_path else None
        try:
            for line in process.stdout:
                if log_handle:
                    log_handle.write(line)
                    log_handle.flush()
                if verbose or not is_spam_line(line):
                    print(line.rstrip())
        finally:
            if log_handle:
                log_handle.close()

    pump = threading.Thread(target=_pump, daemon=True)
    pump.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.terminate()
        pump.join(timeout=30)
        raise
    pump.join(timeout=30)
    return process.returncode, log_path
