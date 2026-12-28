#!/usr/bin/env python3
"""Build a standalone, zero-dependency Windows executable (`nx2ohos-Studio.exe`) via PyInstaller.

Usage:
    python scripts/build_studio_exe.py [--onefile] [--out DIR] [--dry-run]

Bundles:
- Python runtime + PyQt5 + capstone + lz4 + zstd + pillow
- nx2ohos/porter package + studio_entry.py
- nx2ohos/nxnative/dm/tools (pack_server.py, pack_game.py, patch_nso.py, ...)
- nx2ohos/nxnative/dm/games (game profiles)
- Multi-resolution hexagonal NX prism `.ico` icon
"""

from __future__ import annotations

import argparse
import ast
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
NX2OHOS = REPO / "nx2ohos"
NXNATIVE = NX2OHOS / "nxnative"
ENTRY_SCRIPT = NX2OHOS / "porter" / "studio_entry.py"
QT_RUNTIME_HOOK = NX2OHOS / "porter" / "pyi_rth_nx2ohos_qt.py"
DEFAULT_OUT = REPO / ".tmp" / "studio_dist"
APP_NAME = "nx2ohos-Studio"


def generate_studio_ico(dest: Path) -> Path:
    """Render our hexagonal NX prism emblem to a multi-size Windows `.ico` file using Pillow."""
    from PIL import Image, ImageDraw

    dest.parent.mkdir(parents=True, exist_ok=True)
    base_size = 256
    img = Image.new("RGBA", (base_size, base_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    cx = cy = base_size / 2.0
    r = base_size * 0.44
    pts = [
        (cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a)))
        for a in (-90, -30, 30, 90, 150, 210)
    ]
    draw.polygon(pts, fill=(11, 19, 38, 255))
    # Hexagonal glowing rim
    for i in range(6):
        p1, p2 = pts[i], pts[(i + 1) % 6]
        col = (56, 189, 248, 255) if i < 2 else ((129, 140, 248, 255) if i < 4 else (251, 113, 133, 255))
        draw.line([p1, p2], fill=col, width=14)

    # Inner cyan (<) and coral (>) chevrons + center white core
    m = base_size * 0.29
    draw.line([(cx - m * 0.72, cy - m * 0.55), (cx - m * 0.12, cy)], fill=(56, 189, 248, 255), width=18)
    draw.line([(cx - m * 0.12, cy), (cx - m * 0.72, cy + m * 0.55)], fill=(56, 189, 248, 255), width=18)
    draw.line([(cx + m * 0.72, cy - m * 0.55), (cx + m * 0.12, cy)], fill=(251, 113, 133, 255), width=18)
    draw.line([(cx + m * 0.12, cy), (cx + m * 0.72, cy + m * 0.55)], fill=(251, 113, 133, 255), width=18)
    dot = 12
    draw.ellipse([(cx - dot, cy - dot), (cx + dot, cy + dot)], fill=(248, 250, 252, 255))

    img.save(dest, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return dest


_POSIX_ONLY = {"fcntl", "termios", "pwd", "grp", "resource", "readline", "tty", "pty", "posix", "tkinter", "curses", "syslog"}

BUNDLE_NXNATIVE_DIRS: tuple[str, ...] = (
    "dm/tools",
    "dm/games",
    "dm/gfx/tools",
    "dm/gfx/nvn",
    "dm/third_party/ryujinx",
    "dm/host",
    "dm/compat",
    "dm/ohos",
    "scripts",
)

_STAGE_SKIP_DIRS = {"bin", "obj", "out", ".hvigor", "oh_modules", "__pycache__", "cov", ".pytest_cache"}
_STAGE_SKIP_SUFFIXES = {".pyc", ".pyo", ".hap", ".so", ".o"}


def stage_nxnative_subset(src_root: Path, dst_root: Path) -> Path:
    """Copy required nxnative subtrees into a clean staging directory, excluding build artifacts."""
    if dst_root.exists():
        shutil.rmtree(dst_root)
    dst_root.mkdir(parents=True, exist_ok=True)

    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            if name in _STAGE_SKIP_DIRS:
                ignored.add(name)
            elif Path(name).suffix.lower() in _STAGE_SKIP_SUFFIXES:
                ignored.add(name)
        return ignored

    for rel in BUNDLE_NXNATIVE_DIRS:
        src = src_root / rel
        if src.is_dir():
            shutil.copytree(src, dst_root / rel, ignore=_ignore)
    return dst_root


def discover_dynamic_stdlib_imports() -> list[str]:
    """Scan bundled nxnative Python scripts via AST so PyInstaller includes every stdlib module they import."""
    dirs = (
        NXNATIVE / "dm" / "tools",
        NXNATIVE / "dm" / "games",
        NXNATIVE / "dm" / "gfx" / "tools",
        NXNATIVE / "scripts",
    )
    found: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for py in d.glob("*.py"):
            try:
                tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    found.add(node.module.split(".")[0])
    return sorted(m for m in found if m in sys.stdlib_module_names and m not in _POSIX_ONLY)


def build_pyinstaller_cmd(
    out_dir: Path,
    ico_path: Path | None = None,
    onefile: bool = False,
    nxnative_root: Path | None = None,
) -> list[str]:
    sep = ";" if os.name == "nt" else ":"
    work_dir = out_dir / "build"
    spec_dir = out_dir / "spec"
    dist_dir = out_dir / "dist"
    nx_root = nxnative_root if nxnative_root is not None else NXNATIVE

    add_data_args: list[str] = []
    for rel in BUNDLE_NXNATIVE_DIRS:
        src = nx_root / rel
        if src.is_dir():
            add_data_args.extend(["--add-data", f"{src}{sep}nxnative/{rel}"])

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onefile" if onefile else "--onedir",
        "--name",
        APP_NAME,
        "--paths",
        str(NX2OHOS),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        *add_data_args,
        "--collect-submodules",
        "porter",
        "--collect-all",
        "qfluentwidgets",
        "--collect-all",
        "Crypto",
        "--hidden-import",
        "PyQt5.sip",
        "--hidden-import",
        "capstone",
        "--hidden-import",
        "lz4.block",
        "--hidden-import",
        "backports.zstd",
        "--hidden-import",
        "Crypto.Cipher.AES",
        "--hidden-import",
        "Crypto.Util.Counter",
        "--hidden-import",
        "runpy",
        "--collect-submodules",
        "fontTools",
        *[arg for mod in discover_dynamic_stdlib_imports() for arg in ("--hidden-import", mod)],
        "--hidden-import",
        "xml.etree.ElementTree",
        "--hidden-import",
        "http.server",
        "--hidden-import",
        "urllib.request",
        "--hidden-import",
        "urllib.parse",
        "--hidden-import",
        "concurrent.futures",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "matplotlib",
    ]
    if QT_RUNTIME_HOOK.is_file():
        cmd += ["--runtime-hook", str(QT_RUNTIME_HOOK)]
    if ico_path and ico_path.is_file():
        cmd += ["--icon", str(ico_path)]
    cmd.append(str(ENTRY_SCRIPT))
    return cmd


def verify_qt_bundle(target: Path, onefile: bool = False) -> list[str]:
    """Verify required Windows Qt5 runtime binaries & platform plugin exist in the built bundle.

    Returns a list of missing item descriptions (empty list means OK).
    """
    required = ("qwindows.dll", "qt5core.dll", "qt5gui.dll")
    if onefile:
        try:
            from PyInstaller.archive.readers import CArchiveReader

            reader = CArchiveReader(str(target))
            names = {Path(k).name.lower() for k in reader.toc.keys()}
        except Exception as exc:
            return [f"could not inspect onefile archive: {exc}"]
    else:
        if not target.is_dir():
            return [f"bundle directory missing: {target}"]
        names = {p.name.lower() for p in target.rglob("*.dll")}
    return [r for r in required if r not in names]


def smoke_test_studio_exe(target: Path, onefile: bool = False, timeout: int = 60) -> int:
    """Run `<exe> --check-qt` under an adversarial Windows environment.

    Copies the built bundle into a Chinese directory, strips PATH to System32/Windows
    so the host Python/PyQt5 cannot mask missing DLLs, sets Chinese TEMP/TMP, and
    injects polluted QT_* variables. Returns the child process exit code (0 = pass).
    """
    with tempfile.TemporaryDirectory(prefix="nx2ohos_smoke_") as td:
        base = Path(td)
        cn_install = base / "测试中文安装目录"
        cn_temp = base / "测试中文临时目录"
        cn_install.mkdir(parents=True, exist_ok=True)
        cn_temp.mkdir(parents=True, exist_ok=True)

        if onefile:
            exe = cn_install / target.name
            shutil.copy2(target, exe)
        else:
            copied_dir = cn_install / target.name
            shutil.copytree(target, copied_dir)
            exe = copied_dir / f"{APP_NAME}.exe"

        hostile_env = dict(os.environ)
        win_root = os.environ.get("SystemRoot", r"C:\Windows")
        hostile_env["PATH"] = os.pathsep.join([str(Path(win_root) / "System32"), win_root])
        hostile_env["TEMP"] = str(cn_temp)
        hostile_env["TMP"] = str(cn_temp)
        hostile_env["QT_PLUGIN_PATH"] = r"C:\nonexistent_qt6\plugins"
        hostile_env["QT_QPA_PLATFORM_PLUGIN_PATH"] = r"C:\nonexistent_qt6\plugins\platforms"
        hostile_env["QT_QPA_PLATFORM"] = "xcb"

        proc = subprocess.run([str(exe), "--check-qt"], env=hostile_env, timeout=timeout)
        return int(proc.returncode)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build standalone nx2ohos-Studio.exe via PyInstaller")
    ap.add_argument("--onefile", action="store_true", help="Bundle into a single portable .exe (slower startup)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="Output root directory")
    ap.add_argument("--zip", action="store_true", help="Also create a distributable .zip archive")
    ap.add_argument("--smoke-test", action="store_true", help="Run adversarial Qt --check-qt smoke test after build")
    ap.add_argument("--dry-run", action="store_true", help="Print the PyInstaller command without running it")
    args = ap.parse_args(argv)

    out_dir = Path(args.out).resolve()
    ico_path = out_dir / f"{APP_NAME}.ico"
    stage_root: Path | None = None
    if not args.dry_run:
        stage_root = stage_nxnative_subset(NXNATIVE, out_dir / "stage_nxnative")
        try:
            generate_studio_ico(ico_path)
            print(f"icon: {ico_path}")
        except Exception as exc:
            print(f"warn: could not generate .ico ({exc}), continuing without custom exe icon")
            ico_path = None

    cmd = build_pyinstaller_cmd(out_dir=out_dir, ico_path=ico_path, onefile=args.onefile, nxnative_root=stage_root)
    if args.dry_run:
        print(" ".join(cmd))
        return 0

    proc = subprocess.run(cmd, cwd=str(REPO))
    if proc.returncode != 0:
        print("hint: install PyInstaller first with: pip install pyinstaller", file=sys.stderr)
        return proc.returncode

    dist_dir = out_dir / "dist"
    target = dist_dir / (f"{APP_NAME}.exe" if args.onefile else APP_NAME)
    print(f"built: {target}")

    if os.name == "nt":
        missing = verify_qt_bundle(target, onefile=args.onefile)
        if missing:
            print(f"[RED] Qt5 bundle verification failed; missing: {', '.join(missing)}", file=sys.stderr)
            return 2
        print("verified: Qt5Core.dll, Qt5Gui.dll, platforms/qwindows.dll present")
        if args.smoke_test:
            rc = smoke_test_studio_exe(target, onefile=args.onefile)
            if rc != 0:
                print(f"[RED] Adversarial Qt smoke test failed (exit={rc})", file=sys.stderr)
                return rc
            print("smoke-test: PASSED (--check-qt under Chinese path + stripped PATH + polluted QT_*)")

    if args.zip and target.exists():
        archive = shutil.make_archive(str(out_dir / f"{APP_NAME}-windows-x64"), "zip", root_dir=str(dist_dir), base_dir=target.name)
        print(f"zip:   {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
