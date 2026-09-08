"""Low-overhead resource sampling for long local render jobs."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import threading
import time
from typing import Any


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _system_memory() -> tuple[int | None, int | None, int | None]:
    """Return used, total, and available physical memory in MiB."""
    if os.name == "nt":
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                total = int(status.ullTotalPhys // (1024 * 1024))
                available = int(status.ullAvailPhys // (1024 * 1024))
                return max(total - available, 0), total, available
        except (AttributeError, OSError):
            pass
    try:
        values: dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                key, _, raw = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    values[key] = int(raw.strip().split()[0]) // 1024
        total = values.get("MemTotal")
        available = values.get("MemAvailable")
        if total is not None and available is not None:
            return max(total - available, 0), total, available
    except (OSError, ValueError):
        pass
    return None, None, None


def _gpu_memory(executable: str | None) -> tuple[int | None, int | None]:
    """Return the largest used and total GPU memory reported by nvidia-smi."""
    if not executable:
        return None, None
    try:
        process = subprocess.Popen(
            [executable, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        stdout, _ = process.communicate(timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None, None
    used: list[int] = []
    total: list[int] = []
    for line in (stdout or "").splitlines():
        fields = [item.strip() for item in line.split(",", 1)]
        try:
            if len(fields) >= 1:
                used.append(int(fields[0]))
            if len(fields) >= 2:
                total.append(int(fields[1]))
        except ValueError:
            continue
    return (max(used) if used else None, max(total) if total else None)


class MemorySampler:
    """Sample machine memory while a renderer is running."""

    def __init__(self, interval_seconds: float = 1.0):
        self.interval_seconds = max(float(interval_seconds), 0.2)
        self._nvidia = shutil.which("nvidia-smi")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._started = 0.0
        self._samples = 0
        self._peak_gpu: int | None = None
        self._gpu_total: int | None = None
        self._peak_system: int | None = None
        self._system_total: int | None = None
        self._system_available: int | None = None

    def start(self) -> "MemorySampler":
        self._started = time.perf_counter()
        self._sample()
        self._thread = threading.Thread(target=self._run, name="drama-memory-sampler", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._sample()

    def _sample(self) -> None:
        gpu_used, gpu_total = _gpu_memory(self._nvidia)
        system_used, system_total, system_available = _system_memory()
        with self._lock:
            self._samples += 1
            if gpu_used is not None:
                self._peak_gpu = max(self._peak_gpu or 0, gpu_used)
            if gpu_total is not None:
                self._gpu_total = max(self._gpu_total or 0, gpu_total)
            if system_used is not None:
                self._peak_system = max(self._peak_system or 0, system_used)
            if system_total is not None:
                self._system_total = max(self._system_total or 0, system_total)
            if system_available is not None:
                self._system_available = min(
                    self._system_available if self._system_available is not None else system_available,
                    system_available,
                )

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(self.interval_seconds * 2, 1.0))
        self._sample()
        with self._lock:
            return {
                "peak_gpu_memory_mib": self._peak_gpu,
                "gpu_memory_total_mib": self._gpu_total,
                "peak_system_memory_used_mib": self._peak_system,
                "system_memory_total_mib": self._system_total,
                "minimum_system_memory_available_mib": self._system_available,
                "sample_count": self._samples,
                "elapsed_seconds": round(max(time.perf_counter() - self._started, 0.0), 3),
            }
