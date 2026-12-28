"""PyInstaller runtime hook: harden PyQt5 DLL & platform plugin discovery on Windows.

Fixes "This application failed to start because no Qt platform plugin could be initialized"
caused by:
  1. Polluted system/user QT_QPA_PLATFORM_PLUGIN_PATH or QT_QPA_PLATFORM env vars.
  2. Non-ASCII / Chinese paths in _MEIPASS or install directory breaking Qt5's Latin-1 qt.conf.
  3. Conflicting Qt5Core.dll / MSVCP140.dll earlier in PATH or next to the executable.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

_DLL_DIR_HANDLES: list[object] = []


def _win_short_path(path: Path) -> str:
    s = str(path)
    if os.name != "nt":
        return s
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(s, buf, len(buf))
        if 0 < n < len(buf):
            return buf.value
    except Exception:
        pass
    return s


def _harden_utf8_and_signals() -> None:
    """Force UTF-8 I/O and define POSIX signal shims on Windows before user code runs."""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if sys.platform == "win32":
        import signal

        if not hasattr(signal, "SIGHUP"):
            signal.SIGHUP = signal.SIGTERM
        if not hasattr(signal, "SIGKILL"):
            signal.SIGKILL = 9


def _harden_qt_runtime() -> None:
    if os.name != "nt":
        return

    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        candidates.extend([mp / "PyQt5" / "Qt5", mp / "PyQt5" / "Qt"])
    exe_dir = Path(sys.executable).resolve().parent
    candidates.extend([
        exe_dir / "_internal" / "PyQt5" / "Qt5",
        exe_dir / "_internal" / "PyQt5" / "Qt",
        exe_dir / "PyQt5" / "Qt5",
    ])

    qt_root = next((p for p in candidates if (p / "plugins" / "platforms").is_dir()), None)
    if qt_root is None:
        return

    qt_bin = qt_root / "bin"
    qt_plugins = qt_root / "plugins"
    qt_platforms = qt_plugins / "platforms"

    # Register bundled Qt5 bin and _MEIPASS ahead of system PATH so qwindows.dll always
    # resolves our bundled Qt5Core.dll / Qt5Gui.dll / MSVCP140.dll / VCRUNTIME140*.dll.
    for d in (qt_bin, Path(meipass) if meipass else None):
        if d is not None and d.is_dir():
            ds = str(d)
            if hasattr(os, "add_dll_directory"):
                try:
                    _DLL_DIR_HANDLES.append(os.add_dll_directory(ds))
                except OSError:
                    pass
            cur_path = os.environ.get("PATH", "")
            parts = [p for p in cur_path.split(os.pathsep) if p]
            if ds not in parts:
                os.environ["PATH"] = os.pathsep.join([ds, *parts])

    # Override potentially polluted Qt plugin env vars with our bundled directories.
    # Use 8.3 short ASCII path when available to avoid Qt5 ACP/Latin-1 decoding bugs.
    os.environ["QT_PLUGIN_PATH"] = _win_short_path(qt_plugins)
    os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = _win_short_path(qt_platforms)

    # Clear invalid/non-Windows QT_QPA_PLATFORM values (keep headless test backends).
    plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if plat and plat not in {"windows", "offscreen", "minimal", "direct2d"}:
        os.environ.pop("QT_QPA_PLATFORM", None)


_harden_utf8_and_signals()
_harden_qt_runtime()
