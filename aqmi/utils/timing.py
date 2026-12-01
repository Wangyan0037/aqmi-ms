"""Shared stage timing helpers for pipeline summary output."""

from __future__ import annotations

import time


def format_duration(seconds: float) -> str:
    """Format seconds as compact human-readable duration."""
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    secs = seconds - minutes * 60
    if minutes < 60:
        return f"{minutes}m {secs:04.1f}s"
    hours = minutes // 60
    minutes = minutes % 60
    return f"{hours}h {minutes}m {secs:04.1f}s"


class StageTimer:
    """Track per-stage and total elapsed time; print a boxed summary."""

    def __init__(self, title: str = "处理流程"):
        self.title = title
        self.t0 = time.perf_counter()
        self.stages: list[tuple[str, float]] = []
        self._current: str | None = None
        self._current_t0: float | None = None

    def start(self, name: str) -> None:
        self.end()
        self._current = name
        self._current_t0 = time.perf_counter()

    def end(self) -> None:
        if self._current is None or self._current_t0 is None:
            return
        elapsed = time.perf_counter() - self._current_t0
        self.stages.append((self._current, elapsed))
        print(f"  >> 阶段用时 [{self._current}]: {format_duration(elapsed)}")
        self._current = None
        self._current_t0 = None

    def summary(self) -> float:
        self.end()
        total = time.perf_counter() - self.t0
        print(f"\n{'=' * 60}")
        print(f"{self.title} — 耗时汇总")
        print(f"{'=' * 60}")
        if not self.stages:
            print("  (无已记录阶段)")
        else:
            name_width = max(len(name) for name, _ in self.stages)
            name_width = max(name_width, 4)
            for name, elapsed in self.stages:
                pct = (100.0 * elapsed / total) if total > 0 else 0.0
                print(
                    f"  {name:<{name_width}}  {format_duration(elapsed):>12}  "
                    f"({pct:5.1f}%)"
                )
            print(f"{'-' * 60}")
            print(f"  {'总计':<{name_width}}  {format_duration(total):>12}")
        print(f"{'=' * 60}")
        return total
