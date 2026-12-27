"""Unit tests for porter.gui command builders and OHOS/Windows helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from porter import cli, gui, platform_ohos, toolchain


def test_build_port_cmd_full_options():
    cmd = gui.build_port_cmd(
        folder=r"F:\games\Celeste",
        keys=r"F:\keys\prod.keys",
        out=r"F:\out",
        language="zh-Hans",
        device="192.168.2.158:42213",
        install=True,
        fps60=True,
        experimental=True,
        debug=True,
        dry_run=True,
    )
    assert cmd[1:4] == ["-m", "porter", "port"]
    assert r"F:\games\Celeste" in cmd
    assert "--platform" in cmd and "hap" in cmd
    assert "-k" in cmd and r"F:\keys\prod.keys" in cmd
    assert "-o" in cmd and r"F:\out" in cmd
    assert "-l" in cmd and "zh-Hans" in cmd
    assert "--device" in cmd and "192.168.2.158:42213" in cmd
    for flag in ("--install", "--fps60", "--experimental", "--debug", "--dry-run"):
        assert flag in cmd


def test_build_inspect_pack_server_and_hap_cmds():
    ins = gui.build_inspect_cmd(r"F:\games\Celeste", keys=r"F:\prod.keys")
    assert ins[1:5] == ["-m", "porter", "inspect", r"F:\games\Celeste"]
    assert "-k" in ins

    pk = gui.build_pack_cmd(r"F:\pack", "01002b30028f6000", r"F:\out\celeste.nxpk")
    assert pk[1].endswith("pack_game.py")
    assert "01002B30028F6000" in pk
    assert "--out" in pk

    srv = gui.build_server_cmd(r"F:\out", port=28900, bind="127.0.0.1")
    assert srv[1].endswith("pack_server.py")
    assert "--games-dir" in srv and r"F:\out" in srv
    assert "--port" in srv and "28900" in srv
    assert "--bind" in srv and "127.0.0.1" in srv

    srv_one = gui.build_server_cmd(single_nxpk=r"F:\out\celeste.nxpk", port=28899)
    assert "--nxpk" in srv_one and r"F:\out\celeste.nxpk" in srv_one
    assert "--games-dir" not in srv_one

    hap = gui.build_ohos_hap_cmd(r"F:\hap_out", install=True, lib_path=r"F:\libdmhost.so")
    assert hap[1].endswith("mkhap.py")
    assert "--out" in hap and r"F:\hap_out" in hap
    assert "--lib" in hap and r"F:\libdmhost.so" in hap
    assert "--install" in hap


def test_check_environment_and_devices(monkeypatch: pytest.MonkeyPatch):
    fake_check = toolchain.Check(name="Python", ok=True, detail="3.13", required=True)
    monkeypatch.setattr(toolchain, "checks", lambda keys=None: [fake_check])
    rows = gui.check_environment(keys="foo.keys")
    assert rows == [fake_check.as_dict()]

    monkeypatch.setattr(platform_ohos, "find_hdc", lambda: None)
    assert gui.list_hdc_devices() == []

    monkeypatch.setattr(platform_ohos, "find_hdc", lambda: Path("hdc.exe"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=["hdc"], returncode=0, stdout="192.168.2.158:42213\n[Empty]\n", stderr=""
        ),
    )
    assert gui.list_hdc_devices() == ["192.168.2.158:42213"]


def test_detect_local_ip_returns_string():
    ip = gui.detect_local_ip()
    assert isinstance(ip, str) and len(ip) >= 7


def test_cli_dispatches_gui(monkeypatch: pytest.MonkeyPatch):
    called: list[bool] = []
    monkeypatch.setattr(gui, "launch_gui", lambda: (called.append(True), 0)[1])
    assert cli.main(["gui"]) == 0
    assert called == [True]


def test_pipeline_stage_and_quick_scan(tmp_path: Path):
    assert gui.detect_pipeline_stage("extracting NSP base") == 0
    assert gui.detect_pipeline_stage("patch_nso.py rewriting main") == 1
    assert gui.detect_pipeline_stage("compiling shaders.dmsv") == 2
    assert gui.detect_pipeline_stage("packing Celeste.nxpk") == 3
    assert gui.detect_pipeline_stage("hello world") is None

    cmd_nxpk = gui.build_port_cmd(str(tmp_path), nxpk_only=True)
    assert "--nxpk-only" in cmd_nxpk

    (tmp_path / "game.nsp").write_bytes(b"")
    info = gui.quick_scan_game_folder(str(tmp_path))
    assert info["file_count"] == 1
    assert info["name"] == tmp_path.name

    src_nxpk = tmp_path / "Celeste.nxpk"
    src_nxpk.write_bytes(b"NXPK\x01\x00\x00\x00" + b"01002B30028F6000" + b"\x00" * 56)
    lib_dir = tmp_path / "lib"
    added = gui.add_nxpk_files([str(src_nxpk)], lib_dir)
    assert len(added) == 1 and added[0].is_file()
    scanned = gui.scan_nxpk_library(lib_dir)
    assert len(scanned) == 1
    assert scanned[0]["title"] == "01002B30028F6000"
    assert scanned[0]["name"] == "Celeste"


def test_pack_server_lan_discovery_probe():
    import importlib.util
    import json
    import socket
    import threading

    spec = importlib.util.spec_from_file_location("pack_server", gui.NXNATIVE / "dm" / "tools" / "pack_server.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    beacon = json.loads(mod.build_discovery_beacon(28899, packs_count=2, ip="192.168.2.2", host_name="TEST-PC").decode())
    assert beacon["magic"] == "NX2OHOS_PACK_V1"
    assert beacon["url"] == "http://192.168.2.2:28899"
    assert beacon["packs"] == 2

    # End-to-end local UDP probe test on an ephemeral port
    import time

    stop_ev = threading.Event()
    test_port = 39898
    mod.start_lan_discovery(28899, lambda: 3, stop_ev, discover_port=test_port)
    time.sleep(0.15)
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(2.0)
    try:
        client.sendto(b'{"magic":"NX2OHOS_DISCOVER_V1"}', ("127.0.0.1", test_port))
        data, _addr = client.recvfrom(1024)
        reply = json.loads(data.decode("utf-8"))
        assert reply["magic"] == "NX2OHOS_PACK_V1"
        assert reply["port"] == 28899
        assert reply["packs"] == 3
    finally:
        stop_ev.set()
        client.close()


def test_frozen_dispatch_and_studio_exe_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib.util
    import sys

    from porter import studio_entry

    # Frozen mode dispatches through sys.executable --internal-*
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert gui.build_port_cmd(r"F:\g", nxpk_only=True)[:2] == [sys.executable, "--internal-porter"]
    assert gui.build_server_cmd(games_dir=r"F:\lib")[:2] == [sys.executable, "--internal-pack-server"]

    # studio_entry dispatches --internal-porter to cli.main
    seen: list[list[str]] = []
    monkeypatch.setattr(cli, "main", lambda argv: (seen.append(list(argv)), 0)[1])
    assert studio_entry.main(["--internal-porter", "doctor"]) == 0
    assert seen == [["doctor"]]

    # build_studio_exe generates real .ico and valid PyInstaller command
    bpath = gui.NXNATIVE.parent.parent / "scripts" / "build_studio_exe.py"
    spec = importlib.util.spec_from_file_location("build_studio_exe", bpath)
    assert spec and spec.loader
    bmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bmod)

    ico = bmod.generate_studio_ico(tmp_path / "studio.ico")
    assert ico.is_file() and ico.stat().st_size > 500
    cmd = bmod.build_pyinstaller_cmd(tmp_path, ico_path=ico, onefile=True)
    assert "--onefile" in cmd and "--windowed" in cmd
    assert "--runtime-hook" in cmd
    assert any("pyi_rth_nx2ohos_qt.py" in a for a in cmd)
    assert str(ico) in cmd

    # verify_qt_bundle detects missing vs present Qt5 DLLs in onedir layout
    fake_bundle = tmp_path / "nx2ohos-Studio"
    (fake_bundle / "_internal" / "PyQt5" / "Qt5" / "bin").mkdir(parents=True)
    (fake_bundle / "_internal" / "PyQt5" / "Qt5" / "plugins" / "platforms").mkdir(parents=True)
    assert set(bmod.verify_qt_bundle(fake_bundle, onefile=False)) == {"qwindows.dll", "qt5core.dll", "qt5gui.dll"}
    (fake_bundle / "_internal" / "PyQt5" / "Qt5" / "bin" / "Qt5Core.dll").write_bytes(b"MZ")
    (fake_bundle / "_internal" / "PyQt5" / "Qt5" / "bin" / "Qt5Gui.dll").write_bytes(b"MZ")
    (fake_bundle / "_internal" / "PyQt5" / "Qt5" / "plugins" / "platforms" / "qwindows.dll").write_bytes(b"MZ")
    assert bmod.verify_qt_bundle(fake_bundle, onefile=False) == []


def test_configure_qt_runtime_sanitizes_polluted_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os
    import sys

    from porter import studio_entry

    fake_mei = tmp_path / "中文路径" / "_MEI12345"
    qt_bin = fake_mei / "PyQt5" / "Qt5" / "bin"
    qt_plugins = fake_mei / "PyQt5" / "Qt5" / "plugins"
    qt_platforms = qt_plugins / "platforms"
    qt_bin.mkdir(parents=True)
    qt_platforms.mkdir(parents=True)

    monkeypatch.setattr(sys, "_MEIPASS", str(fake_mei), raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    env = {
        "PATH": r"C:\Windows\System32",
        "QT_PLUGIN_PATH": r"C:\broken\qt6\plugins",
        "QT_QPA_PLATFORM_PLUGIN_PATH": r"C:\broken\qt6\plugins\platforms",
        "QT_QPA_PLATFORM": "xcb",
    }
    resolved = studio_entry.configure_qt_runtime(env=env)
    assert resolved == qt_plugins
    if os.name == "nt":
        assert str(qt_bin) in env["PATH"].split(os.pathsep)
        assert Path(env["QT_PLUGIN_PATH"]).resolve() == qt_plugins.resolve()
        assert Path(env["QT_QPA_PLATFORM_PLUGIN_PATH"]).resolve() == qt_platforms.resolve()
        assert "QT_QPA_PLATFORM" not in env

        # Headless test backend (offscreen) is preserved
        env["QT_QPA_PLATFORM"] = "offscreen"
        studio_entry.configure_qt_runtime(env=env)
        assert env["QT_QPA_PLATFORM"] == "offscreen"

    # --check-qt dispatches to _check_qt
    monkeypatch.setattr(studio_entry, "_check_qt", lambda: 0)
    assert studio_entry.main(["--check-qt"]) == 0


def test_pyi_runtime_hook_and_adversarial_smoke_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib.util
    import os
    import sys

    # 1. Execute pyi_rth_nx2ohos_qt.py directly under a fake frozen Chinese _MEIPASS + polluted QT_* env
    fake_mei = tmp_path / "中文目录" / "_MEI999"
    qt_bin = fake_mei / "PyQt5" / "Qt5" / "bin"
    qt_plugins = fake_mei / "PyQt5" / "Qt5" / "plugins"
    qt_platforms = qt_plugins / "platforms"
    qt_bin.mkdir(parents=True)
    qt_platforms.mkdir(parents=True)

    monkeypatch.setattr(sys, "_MEIPASS", str(fake_mei), raising=False)
    monkeypatch.setenv("QT_PLUGIN_PATH", r"C:\bad\qt6\plugins")
    monkeypatch.setenv("QT_QPA_PLATFORM_PLUGIN_PATH", r"C:\bad\qt6\plugins\platforms")
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")

    hook_path = gui.NXNATIVE.parent / "porter" / "pyi_rth_nx2ohos_qt.py"
    spec = importlib.util.spec_from_file_location("pyi_rth_nx2ohos_qt_test", hook_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    if os.name == "nt":
        assert Path(os.environ["QT_PLUGIN_PATH"]).resolve() == qt_plugins.resolve()
        assert Path(os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"]).resolve() == qt_platforms.resolve()
        assert "QT_QPA_PLATFORM" not in os.environ

    # 2. Verify build_studio_exe.smoke_test_studio_exe stages into a Chinese path and injects hostile env
    bpath = gui.NXNATIVE.parent.parent / "scripts" / "build_studio_exe.py"
    bspec = importlib.util.spec_from_file_location("build_studio_exe_smoke", bpath)
    assert bspec and bspec.loader
    bmod = importlib.util.module_from_spec(bspec)
    bspec.loader.exec_module(bmod)

    fake_bundle = tmp_path / "nx2ohos-Studio"
    fake_bundle.mkdir()
    (fake_bundle / "nx2ohos-Studio.exe").write_bytes(b"MZ")

    captured: dict[str, object] = {}

    def fake_run(cmd, env=None, timeout=None):
        captured["cmd"] = cmd
        captured["env"] = env
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert bmod.smoke_test_studio_exe(fake_bundle, onefile=False) == 0
    assert captured["cmd"][1] == "--check-qt"
    assert "测试中文安装目录" in captured["cmd"][0]
    env = captured["env"]
    assert isinstance(env, dict)
    assert "测试中文临时目录" in env["TEMP"]
    assert env["QT_QPA_PLATFORM"] == "xcb"
    assert env["QT_QPA_PLATFORM_PLUGIN_PATH"] == r"C:\nonexistent_qt6\plugins\platforms"
    assert "Python" not in env["PATH"]
