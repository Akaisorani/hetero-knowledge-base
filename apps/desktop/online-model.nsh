; Preserve the V0.9.6 resources before its uninstaller has a chance to delete them.
; The CLI verifies both pinned SHA-256 values before using this separate legacy directory.
!define HETEROKB_ONLINE
!include "${__FILEDIR__}\install-location.nsh"

!macro PreserveLegacyModel ROOT
  ${If} ${FileExists} "${ROOT}\runtime\model\model.onnx"
  ${AndIf} ${FileExists} "${ROOT}\runtime\model\tokenizer.json"
    Push $1
    ReadEnvStr $1 "LOCALAPPDATA"
    ${If} $1 == ""
      StrCpy $1 "$LOCALAPPDATA"
    ${EndIf}
    StrCpy $1 "$1\com.heterokb.desktop\models\legacy-e5-614241f6"
    ClearErrors
    CreateDirectory "$1"
    CopyFiles /SILENT /FILESONLY "${ROOT}\runtime\model\model.onnx" "$1"
    CopyFiles /SILENT /FILESONLY "${ROOT}\runtime\model\tokenizer.json" "$1"
    ${If} ${Errors}
      SetErrorLevel 1
      Abort "Could not preserve the existing E5 model. Free disk space and retry."
    ${EndIf}
    Pop $1
  ${EndIf}
!macroend

!define MUI_CUSTOMFUNCTION_GUIINIT PreserveRegisteredE5
Function PreserveRegisteredE5
  Push $0
  ReadRegStr $0 HKCU "Software\heterokb\Hetero Knowledge Base" ""
  ${If} $0 != ""
    !insertmacro PreserveLegacyModel $0
    !insertmacro ForgetUpgradeFixture $0
  ${EndIf}
  Pop $0
FunctionEnd

!macro NSIS_HOOK_PREINSTALL
  !insertmacro PreserveLegacyModel $INSTDIR
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ; The installer owns these files. Keep a single copy outside the install directory.
  Delete "$INSTDIR\runtime\model\model.onnx"
  Delete "$INSTDIR\runtime\model\tokenizer.json"
  Delete "$INSTDIR\runtime\model\manifest.json"
  Delete "$INSTDIR\runtime\model\LICENSE"
  RMDir "$INSTDIR\runtime\model"
!macroend
