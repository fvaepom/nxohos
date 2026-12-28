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
import runpy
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


def _harden_process_runtime() -> None:
    """Ensure UTF-8 stdio/env and Windows signal shims before any worker or GUI runs."""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    elif hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
    elif hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.platform == "win32":
        import signal

        if not hasattr(signal, "SIGHUP"):
            signal.SIGHUP = signal.SIGTERM
        if not hasattr(signal, "SIGKILL"):
            signal.SIGKILL = 9


def _run_python_invocation(args: list[str]) -> int | None:
    """Handle `sys.executable [-u|-B|...] <script.py|-m mod|-c code> ...` in frozen builds.

    When porter / build_ipa_from_nsp spawns helper scripts (patch_nso.py, shader_split.py,
    shader_vk.py, pack_game.py, make_ext_font.py, ...) via `sys.executable`, the frozen
    Studio exe must execute them in-process instead of launching a second GUI window.
    Returns an integer exit code if `args` was a Python invocation, else None.
    """
    i = 0
    simple_flags = {"-u", "-B", "-E", "-s", "-S", "-O", "-OO", "-I"}
    while i < len(args):
        tok = args[i]
        if tok in simple_flags:
            i += 1
            continue
        if tok == "-X" and i + 1 < len(args):
            i += 2
            continue
        break
    if i >= len(args):
        return None

    head = args[i]
    rest = args[i + 1 :]
    old_argv = sys.argv
    old_path = list(sys.path)
    try:
        if head == "-c" and rest:
            code = rest[0]
            sys.argv = ["-c", *rest[1:]]
            ns = {"__name__": "__main__", "__package__": None}
            exec(compile(code, "<string>", "exec"), ns)
            return 0

        if head == "-m" and rest:
            mod = rest[0]
            sys.argv = [mod, *rest[1:]]
            runpy.run_module(mod, run_name="__main__", alter_sys=True)
            return 0

        if head.lower().endswith(".py"):
            script = Path(head)
            if not script.is_file():
                print(f"[RED] helper script not found: {script}", file=sys.stderr)
                return 2
            script_abs = script.resolve()
            from porter.paths import NXNATIVE

            for extra in (
                str(script_abs.parent),
                str(NXNATIVE / "dm" / "tools"),
                str(NXNATIVE / "dm" / "games"),
                str(NXNATIVE / "dm" / "gfx" / "tools"),
            ):
                if extra not in sys.path:
                    sys.path.insert(0, extra)
            sys.argv = [str(script_abs), *rest]
            runpy.run_path(str(script_abs), run_name="__main__")
            return 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return int(code)
        print(str(code), file=sys.stderr)
        return 1
    finally:
        sys.argv = old_argv
        sys.path[:] = old_path

    return None


def main(argv: list[str] | None = None) -> int:
    import traceback

    _harden_process_runtime()

    try:
        args = list(sys.argv[1:] if argv is None else argv)
        if args and args[0] == "--internal-porter":
            from porter import cli

            return int(cli.main(args[1:]))
        if args and args[0] == "--internal-pack-server":
            return _run_pack_server(args[1:])
        if args and args[0] == "--check-qt":
            return _check_qt()
        py_rc = _run_python_invocation(args)
        if py_rc is not None:
            return py_rc
        configure_qt_runtime()
        from porter import gui

        return int(gui.launch_gui())
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 1
    except Exception:
        tb = traceback.format_exc()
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
            (log_dir / "studio_crash.log").write_text(diag + tb, encoding="utf-8")
        except OSError:
            pass
        try:
            sys.stderr.write(tb)
            sys.stderr.flush()
        except Exception:
            pass
        # Avoid PyInstaller windowed bootloader modal "Unhandled exception in script" dialogs
        # hanging headless worker invocations or GUI startups.
        if getattr(sys, "frozen", False):
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
