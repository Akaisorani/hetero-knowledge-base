; Earlier upgrade tests left a remembered path under a marked test directory.
; Preserve a normal user-selected install location and only discard that fixture path.
!macro ForgetUpgradeFixture ROOT
  ${If} $INSTDIR == "${ROOT}"
  ${AndIf} ${FileExists} "${ROOT}\..\.desktop-upgrade-test"
    StrCpy $INSTDIR "$LOCALAPPDATA\Hetero Knowledge Base"
  ${EndIf}
!macroend

!ifndef HETEROKB_ONLINE
!define MUI_CUSTOMFUNCTION_GUIINIT UseProductionInstallLocation
Function UseProductionInstallLocation
  Push $0
  ReadRegStr $0 HKCU "Software\heterokb\Hetero Knowledge Base" ""
  !insertmacro ForgetUpgradeFixture $0
  Pop $0
FunctionEnd
!endif
