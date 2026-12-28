# nxnative's own tools, used as libraries: the NSP script's steps (scripts/build_ipa_from_nsp.py: NSP scan, extraction, rewrite, shader split, stage reuse, progress), the game profiles
# (dm/games/game.py), the guesses from game files (dm/games/profile_guess.py), the control data reader (dm/tools/nacp.py) and the port profile (dm/tools/port_profile.py).
# Importing them instead of copying keeps one implementation of each step; what differs on HarmonyOS (the rewrite target, the Vulkan shaders, the host, the HAP) is in porter.pipeline
# and porter.platform_ohos. build_ipa_from_nsp.py is the engine's shared NSP pipeline (its name is historical); the HarmonyOS port uses its scan/extract/rewrite/split steps.
import importlib.util, sys, types

if sys.platform == 'win32':
    import signal
    if 'fcntl' not in sys.modules:
        # Upstream build_ipa_from_nsp imports dm/tools/tree_tar.py which imports POSIX-only fcntl for flock().
        # Provide a minimal Windows shim so `python -m porter` works on Windows hosts without patching upstream.
        _fcntl = types.ModuleType('fcntl')
        _fcntl.LOCK_SH, _fcntl.LOCK_EX, _fcntl.LOCK_NB, _fcntl.LOCK_UN = 1, 2, 4, 8
        _fcntl.flock = lambda fd, op: None
        sys.modules['fcntl'] = _fcntl
    if not hasattr(signal, 'SIGHUP'):
        signal.SIGHUP = signal.SIGTERM
    if not hasattr(signal, 'SIGKILL'):
        signal.SIGKILL = 9   # distinct from SIGTERM (15) so proc_group._signal() calls p.kill() instead of spinning in stop_all()

from porter.paths import DM, NXNATIVE

for d in (DM / 'games', DM / 'tools'):
    if str(d) not in sys.path: sys.path.insert(0, str(d))

import port_profile   # noqa: E402
import game           # noqa: E402
import nacp           # noqa: E402
import profile_guess  # noqa: E402


def _load_nsp():
    spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', NXNATIVE / 'scripts/build_ipa_from_nsp.py')
    m = importlib.util.module_from_spec(spec)
    if sys.platform == 'win32':
        # Upstream dmsh_mtlcache probes APFS clonefile via ctypes.CDLL(None), which raises TypeError on Windows.
        import ctypes
        orig_cdll = ctypes.CDLL
        ctypes.CDLL = lambda name, *a, **kw: types.SimpleNamespace() if name is None else orig_cdll(name, *a, **kw)
        try: spec.loader.exec_module(m)
        finally: ctypes.CDLL = orig_cdll
        if hasattr(m, 'NX_EXTRACT'):
            if not str(m.NX_EXTRACT).lower().endswith('.exe'):
                m.NX_EXTRACT = str(m.NX_EXTRACT) + '.exe'

            def _win_find_nx_extract(repo, env):
                import os, shutil, subprocess
                from pathlib import Path
                from porter import paths, toolchain

                repo = Path(repo)
                want = m.nx_extract_source_sha(repo)
                run_env = dict(os.environ if env is None else env)
                dotnet = toolchain.find_dotnet()
                if dotnet and not run_env.get('DOTNET_ROOT'):
                    run_env['DOTNET_ROOT'] = str(toolchain.dotnet_root(dotnet))

                def _probe(cand: Path) -> bool:
                    if not cand.is_file():
                        return False
                    try:
                        r = subprocess.run(
                            [str(cand), '--source-sha'],
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            env=run_env, timeout=getattr(m, 'FIRST_START_S', 30),
                        )
                    except (OSError, subprocess.SubprocessError):
                        return False
                    got = r.stdout.strip()
                    return r.returncode == 0 and bool(got) and (got == want or cand == repo / m.NX_EXTRACT)

                repo_exe = repo / m.NX_EXTRACT
                cached_dir = paths.user_dir() / 'tools' / 'nx_extract'
                cached_exe = cached_dir / 'nx_extract.exe'
                for cand in (repo_exe, cached_exe):
                    if _probe(cand):
                        return cand

                # Auto-build Windows nx_extract.exe from in-repo C# source (macOS universal Mach-O fails with WinError 193).
                src = repo / 'dm/tools/nx_extract'
                if not (src / 'nx_extract.csproj').is_file():
                    raise m.BuildError(f'nx_extract.exe not found and source project missing: {src}')
                if dotnet is None:
                    raise m.BuildError(
                        'nx_extract.exe is missing on Windows and no .NET SDK was found to build it: '
                        'install .NET 10 SDK or run `porter tools --download`'
                    )
                partial = cached_dir.with_name('nx_extract.partial')
                shutil.rmtree(partial, ignore_errors=True)
                partial.mkdir(parents=True, exist_ok=True)
                pub = subprocess.run(
                    [
                        str(dotnet), 'publish', str(src),
                        '-r', 'win-x64', '-c', 'Release',
                        '--self-contained', 'false',
                        '-p:PublishAot=false',
                        '-p:PublishSingleFile=true',
                        '-o', str(partial),
                        '-nologo', '-v', 'quiet',
                    ],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', env=run_env,
                )
                built = partial / 'nx_extract.exe'
                if pub.returncode != 0 or not built.is_file():
                    shutil.rmtree(partial, ignore_errors=True)
                    detail = (pub.stderr or pub.stdout or f'exit code {pub.returncode}').strip()
                    raise m.BuildError(f'failed to build Windows nx_extract.exe via dotnet publish: {detail[:400]}')
                shutil.rmtree(cached_dir, ignore_errors=True)
                partial.replace(cached_dir)
                if not _probe(cached_exe):
                    raise m.BuildError(f'built nx_extract.exe failed --source-sha check: {cached_exe}')
                return cached_exe

            m.find_nx_extract = _win_find_nx_extract
        if hasattr(m, 'ensure_arm32_xlate'):
            def _win_ensure_arm32_xlate(repo, dst_dir, logs):
                import os, shutil, tempfile
                from pathlib import Path
                from porter import toolchain
                repo, dst_dir, logs = Path(repo), Path(dst_dir), Path(logs)
                src = repo / 'dm/tools/arm32_xlate.c'
                hdr = repo / 'dm/host/arm32.h'
                exe = dst_dir / 'arm32_xlate'
                kf = dst_dir / 'arm32_xlate.key'
                key = m.fingerprint(('files', [src, hdr]))
                if exe.is_file() and m.reused(kf, key) is not None:
                    return exe
                clang = toolchain.find_host_clang()
                if clang is None:
                    raise m.BuildError(
                        '32-bit ARM games require a host clang to build arm32_xlate: '
                        'install LLVM or MSYS2 (clang64/mingw64), or set DM_HOST_CLANG'
                    )
                # MinGW64 ld fails on non-ASCII (e.g. Chinese) input/output paths; compile in an ASCII temp directory.
                base_tmp = Path(tempfile.gettempdir())
                if not str(base_tmp).isascii():
                    drive = Path(os.environ.get('SystemDrive', 'C:') + '\\')
                    base_tmp = drive / 'Temp'
                    base_tmp.mkdir(parents=True, exist_ok=True)
                tmp_dir = Path(tempfile.mkdtemp(prefix='nx2ohos_arm32_', dir=str(base_tmp)))
                try:
                    (tmp_dir / 'tools').mkdir()
                    (tmp_dir / 'host').mkdir()
                    tmp_src = tmp_dir / 'tools' / 'arm32_xlate.c'
                    shutil.copy2(src, tmp_src)
                    shutil.copy2(hdr, tmp_dir / 'host' / 'arm32.h')
                    tmp_out = tmp_dir / 'arm32_xlate.exe'
                    logs.mkdir(parents=True, exist_ok=True)
                    m.run(
                        [str(clang), '-O2', '-Wall', '-Wextra', '-Wno-unused-function', f'-I{tmp_dir / "host"}', str(tmp_src), '-o', str(tmp_out)],
                        logs / 'build_arm32_xlate.log',
                    )
                    dst_dir.mkdir(parents=True, exist_ok=True)
                    tmp_dst = dst_dir / 'arm32_xlate.partial'
                    shutil.copy2(tmp_out, tmp_dst)
                    tmp_dst.replace(exe)
                    kf.write_text(f'{key}\n')
                    return exe
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            m.ensure_arm32_xlate = _win_ensure_arm32_xlate
    else:
        spec.loader.exec_module(m)
    m.nacp, m.pg = nacp, profile_guess   # module globals its main() sets
    if sys.platform != 'darwin': m.can_clone = lambda d: False   # APFS clones (clonefile) exist only on a Mac
    files = m.profile_files   # the shader stages' reuse keys: port.tsv changes no shader (an edit to it must not re-split and re-translate the shaders)
    m.profile_files = lambda g: [p for p in files(g) if p.name != 'port.tsv']
    return m


nsp = _load_nsp()
BuildError, PROG, say = nsp.BuildError, nsp.PROG, nsp.say