#!/usr/bin/env python3
"""Standalone entry point for frozen `nx2ohos-Studio.exe` (PyInstaller).

Dispatches internal worker invocations in-process so the packaged Windows executable
requires zero external Python installation:
    nx2ohos-Studio.exe                             -> launches Obsidian Glass Studio GUI
    nx2ohos-Studio.exe --internal-porter <args>    -> runs porter.cli.main(args)
    nx2ohos-Studio.exe --internal-pack-server <..> -> runs dm/tools/pack_server.py
    nx2ohos-Studio.exe --check-qt                  -> headless/native Qt plugin smoke check
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
from pathlib import Path

_DLL_DIR_HANDLES: list[object] = []
_VALID_WIN_PLATFORMS = {"windows", "offscreen", "minimal", "direct2d"}


def _win_short_path(path: Path) -> str:
    """Return Windows 8.3 ASCII short path when available, falling back to full Unicode path."""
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


def _find_qt_root() -> Path | None:
    """Locate the bundled (or installed) PyQt5 Qt5 root containing `plugins/platforms`."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        candidates.extend([mp / "PyQt5" / "Qt5", mp / "PyQt5" / "Qt"])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend([
            exe_dir / "_internal" / "PyQt5" / "Qt5",
            exe_dir / "_internal" / "PyQt5" / "Qt",
            exe_dir / "PyQt5" / "Qt5",
        ])
    for cand in candidates:
        if (cand / "plugins" / "platforms").is_dir():
            return cand
    spec = importlib.util.find_spec("PyQt5")
    if spec and spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            base = Path(loc)
            for sub in ("Qt5", "Qt"):
                cand = base / sub
                if (cand / "plugins" / "platforms").is_dir():
                    return cand
    return None


def configure_qt_runtime(env: dict[str, str] | None = None) -> Path | None:
    """Harden Qt5 DLL and platform plugin discovery on Windows before QApplication starts.

    Returns the resolved Qt `plugins` directory (Unicode Path) if found, else None.
    """
    target_env = os.environ if env is None else env
    qt_root = _find_qt_root()
    if qt_root is None:
        return None

    qt_bin = qt_root / "bin"
    qt_plugins = qt_root / "plugins"
    qt_platforms = qt_plugins / "platforms"

    if os.name == "nt":
        meipass = getattr(sys, "_MEIPASS", None)
        for d in (qt_bin, Path(meipass) if meipass else None):
            if d is not None and d.is_dir():
                ds = str(d)
                if env is None and hasattr(os, "add_dll_directory"):
                    try:
                        _DLL_DIR_HANDLES.append(os.add_dll_directory(ds))
                    except OSError:
                        pass
                cur_path = target_env.get("PATH", "")
                parts = [p for p in cur_path.split(os.pathsep) if p]
                if ds not in parts:
                    target_env["PATH"] = os.pathsep.join([ds, *parts])

        target_env["QT_PLUGIN_PATH"] = _win_short_path(qt_plugins)
        target_env["QT_QPA_PLATFORM_PLUGIN_PATH"] = _win_short_path(qt_platforms)

        plat = target_env.get("QT_QPA_PLATFORM", "").strip().lower()
        if plat and plat not in _VALID_WIN_PLATFORMS:
            target_env.pop("QT_QPA_PLATFORM", None)

    return qt_plugins


def _check_qt() -> int:
    """Verify PyQt5 platform plugin can be initialized cleanly (CI & local smoke test)."""
    plugins_dir = configure_qt_runtime()
    from PyQt5.QtCore import QCoreApplication
    from PyQt5.QtWidgets import QApplication

    if plugins_dir is not None and plugins_dir.is_dir():
        QCoreApplication.setLibraryPaths([str(plugins_dir)])
    app = QApplication.instance() or QApplication([])
    plat = app.platformName()
    print(f"QT_OK platform={plat} plugins={plugins_dir}")
    app.quit()
    return 0 if plat else 1


def _run_pack_server(args: list[str]) -> int:
    from porter.paths import NXNATIVE

    script = NXNATIVE / "dm" / "tools" / "pack_server.py"
    spec = importlib.util.spec_from_file_location("pack_server", script)
    if spec is None or spec.loader is None:
        print(f"[RED] pack_server.py not found at {script}", file=sys.stderr)
        return 1
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old_argv = sys.argv
    try:
        sys.argv = [str(script), *args]
        mod.main()
        return 0
    finally:
        sys.argv = old_argv


def main(argv: list[str] | None = None) -> int:
    import traceback

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    try:
        args = list(sys.argv[1:] if argv is None else argv)
        if args and args[0] == "--internal-porter":
            from porter import cli

            return int(cli.main(args[1:]))
        if args and args[0] == "--internal-pack-server":
            return _run_pack_server(args[1:])
        if args and args[0] == "--check-qt":
            return _check_qt()
        configure_qt_runtime()
        from porter import gui

        return int(gui.launch_gui())
    except Exception:
        try:
            log_dir = Path(os.environ.get("APPDATA") or Path.home()) / "nx2ohos"
            log_dir.mkdir(parents=True, exist_ok=True)
            diag = (
                f"executable={sys.executable}\n"
                f"frozen={getattr(sys, 'frozen', False)}\n"
                f"_MEIPASS={getattr(sys, '_MEIPASS', None)}\n"
                f"QT_PLUGIN_PATH={os.environ.get('QT_PLUGIN_PATH', '')}\n"
                f"QT_QPA_PLATFORM_PLUGIN_PATH={os.environ.get('QT_QPA_PLATFORM_PLUGIN_PATH', '')}\n"
                f"QT_QPA_PLATFORM={os.environ.get('QT_QPA_PLATFORM', '')}\n\n"
            )
            (log_dir / "studio_crash.log").write_text(diag + traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise


if __name__ == "__main__":
    raise SystemExit(main())
