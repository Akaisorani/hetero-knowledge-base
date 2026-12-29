"""Compile both NSIS preinstall hooks and exercise only disposable program files."""

import _winapi
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "target/desktop/release/runtime"
NSIS = Path(os.environ["LOCALAPPDATA"]) / "tauri/NSIS/makensis.exe"
BRIDGE = "kb-agent-bridge.exe"
CRT = "vcruntime140.dll"


def exercise(folder, hook):
    app = folder / "HKB 测试"
    runtime = app / "runtime"
    runtime.mkdir(parents=True)
    for name in (BRIDGE, CRT):
        shutil.copyfile(RUNTIME / name, runtime / name)
    desktop = app / "kb-desktop.exe"
    desktop.write_bytes(b"old")
    (folder / "replacement").write_bytes(b"new")
    setup = folder / "hook-test.exe"
    script = folder / "fixture.nsi"
    script.write_text(
        rf'''Unicode true
RequestExecutionLevel user
SilentInstall silent
Name "HKB hook test"
OutFile "{setup}"
!include "MUI2.nsh"
!include "{ROOT / 'apps/desktop' / hook}"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!ifdef HETEROKB_ONLINE
Function SkipIfPassive
FunctionEnd
!endif
Section
  StrCpy $INSTDIR "{app}"
  !insertmacro NSIS_HOOK_PREINSTALL
  SetOutPath "$INSTDIR"
  File /oname=kb-desktop.exe "replacement"
  SetOutPath "$INSTDIR\runtime"
  File /oname={BRIDGE} "replacement"
  File /oname={CRT} "replacement"
SectionEnd
''', encoding="utf-8-sig")
    subprocess.run([NSIS, "/V2", script], cwd=folder, check=True)

    def install():
        return subprocess.run([setup, "/S", "/UPDATE"], cwd=folder, timeout=20).returncode

    # The real bridge waits on stdin without reading a workstation profile.
    with subprocess.Popen(
        [runtime / BRIDGE, "--desktop-memory", folder / "unused"],
        cwd=runtime, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as bridge:
        try:
            bridge.wait(timeout=0.5)
            raise AssertionError("bridge exited before upgrade")
        except subprocess.TimeoutExpired:
            pass
        # A second handle denying rename must stop the install before the
        # desktop changes, even after the mapped bridge has been moved aside.
        handle = _winapi.CreateFile(str(runtime / CRT), 0x80000000, 1, 0, 3, 0, 0)
        try:
            assert install() != 0
            assert desktop.read_bytes() == b"old"
            for name in (BRIDGE, CRT):
                assert (runtime / name).read_bytes() == (RUNTIME / name).read_bytes()
        finally:
            _winapi.CloseHandle(handle)
        assert install() == 0
        assert bridge.poll() is None
        for installed in (desktop, runtime / BRIDGE, runtime / CRT):
            assert installed.read_bytes() == b"new"
        assert list(runtime.glob(CRT + ".hkb-inuse-*"))
    assert install() == 0
    assert not list(runtime.glob("*.hkb-inuse-*"))
    print("PASS", hook)


if __name__ == "__main__":
    for hook in ("install-location.nsh", "online-model.nsh"):
        with tempfile.TemporaryDirectory(prefix="hkb-update-") as temp:
            exercise(Path(temp), hook)
