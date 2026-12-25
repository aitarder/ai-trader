"""¿Le sobra memoria y va enchufado este ordenador? Para no lanzar trabajo extra cuando estorbaría al bot.

Sin dependencias: en Windows se pregunta al sistema y en Linux se lee ``/proc`` y ``/sys``. Lo que no se pueda saber
(en Mac, casi todo) es ``None``, y no frena nada.
"""

from __future__ import annotations

import sys
from pathlib import Path


def free_memory_mb() -> int | None:
    """Memoria que se puede usar sin tirar del disco, en MB."""
    if sys.platform == "win32":  # pragma: no cover - solo Windows
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                *((name, ctypes.c_ulonglong) for name in ("total", "free", "tp", "ap", "tv", "av", "aev")),
            ]

        status = Status()
        status.length = ctypes.sizeof(Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return int(status.free) // 2**20
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return None


def on_battery() -> bool | None:
    """¿Está desenchufado?"""
    if sys.platform == "win32":  # pragma: no cover - solo Windows
        import ctypes

        class Power(ctypes.Structure):
            _fields_ = [
                *((name, ctypes.c_ubyte) for name in ("line", "flag", "percent", "saver")),
                ("left", ctypes.c_ulong),
                ("full", ctypes.c_ulong),
            ]

        power = Power()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)) or power.line not in (0, 1):
            return None
        return bool(power.line == 0)
    try:
        lines = [p.read_text(encoding="ascii").strip() for p in Path("/sys/class/power_supply").glob("A*/online")]
    except OSError:
        return None
    return all(x == "0" for x in lines) if lines else None
