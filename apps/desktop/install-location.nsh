; A host such as Codex can keep the bridge and its CRT mapped long after
; the desktop exits. Do this before Tauri extracts the desktop executable.
; Never terminate the host or silently skip overwriting a loaded file.
Function HkbPrepareBinary
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  Delete "$0.hkb-inuse-*"
  hkb_probe:
  IfFileExists "$0" 0 hkb_ready
  ; Do not move a read-only file, directory or reparse point.
  System::Call 'kernel32::GetFileAttributesW(w r0) i.r1'
  IntOp $1 $1 & 0x411
  StrCmp $1 0 0 hkb_blocked
  ; GENERIC_WRITE, share read/write/delete, OPEN_EXISTING (never truncate).
  System::Call 'kernel32::CreateFileW(w r0, i 0x40000000, i 7, p 0, i 3, i 0, p 0) p.r1'
  StrCmp $1 -1 hkb_loaded
  System::Call 'kernel32::CloseHandle(p r1)'
  Goto hkb_ready
  hkb_loaded:
  ; Copy first: running out of space must leave the original name usable.
  ; Park the mapped image, then put the writable copy under the old name
  ; so cancelling a later check still leaves a complete runtime.
  System::Call 'kernel32::GetCurrentProcessId() i.r1'
  StrCpy $2 "$0.hkb-inuse-$1"
  StrCpy $4 "$2.copy"
  System::Call 'kernel32::CopyFileW(w r0, w r4, i 1) i.r3'
  StrCmp $3 0 hkb_blocked
  System::Call 'kernel32::MoveFileW(w r0, w r2) i.r3'
  StrCmp $3 0 hkb_discard_copy
  System::Call 'kernel32::MoveFileW(w r4, w r0) i.r3'
  StrCmp $3 0 0 hkb_ready
  System::Call 'kernel32::MoveFileW(w r2, w r0) i.r3'
  hkb_discard_copy:
  Delete "$4"
  hkb_blocked:
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "无法替换 $0。请关闭正在使用 HKB 的程序，检查磁盘空间和写入权限后重试。$\r$\nCannot replace $0. Close apps using HKB, check free space and write permissions, then retry." /SD IDCANCEL IDRETRY hkb_probe
  SetErrorLevel 1
  Abort
  hkb_ready:
  ClearErrors
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

!macro HkbPrepareRuntime
  Push "$INSTDIR\runtime\kb-agent-bridge.exe"
  Call HkbPrepareBinary
  Push "$INSTDIR\runtime\vcruntime140.dll"
  Call HkbPrepareBinary
  Push "$INSTDIR\runtime\vcruntime140_1.dll"
  Call HkbPrepareBinary
  Push "$INSTDIR\runtime\msvcp140.dll"
  Call HkbPrepareBinary
  Push "$INSTDIR\runtime\msvcp140_1.dll"
  Call HkbPrepareBinary
!macroend

; Earlier upgrade tests left a remembered path under a marked test directory.
; Preserve a normal user-selected install location and only discard that fixture path.
!macro ForgetUpgradeFixture ROOT
  ${If} $INSTDIR == "${ROOT}"
  ${AndIf} ${FileExists} "${ROOT}\..\.desktop-upgrade-test"
    StrCpy $INSTDIR "$LOCALAPPDATA\Hetero Knowledge Base"
  ${EndIf}
!macroend

!ifndef HETEROKB_ONLINE
!macro NSIS_HOOK_PREINSTALL
  !insertmacro HkbPrepareRuntime
!macroend

!define MUI_CUSTOMFUNCTION_GUIINIT UseProductionInstallLocation
Function UseProductionInstallLocation
  Push $0
  ReadRegStr $0 HKCU "Software\heterokb\Hetero Knowledge Base" ""
  !insertmacro ForgetUpgradeFixture $0
  Pop $0
FunctionEnd
!endif
