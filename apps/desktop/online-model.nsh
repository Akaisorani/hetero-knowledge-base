; Preserve the V0.9.6 resources before its uninstaller has a chance to delete them.
; The CLI verifies both pinned SHA-256 values before using this separate legacy directory.
!define HETEROKB_ONLINE
!include "${__FILEDIR__}\install-location.nsh"
!include nsDialogs.nsh

Var VisionChoice
Var SpeechChoice
Var VisionBox
Var SpeechBox
Var ModelRoot

; NSIS skips custom pages in silent mode. SkipIfPassive also covers /P updates.
; Only an explicit visit to this page authorizes the installer to download files.
Page custom ChooseModels RememberModels
Function ChooseModels
  Call SkipIfPassive
  ReadEnvStr $ModelRoot "LOCALAPPDATA"
  ${If} $ModelRoot == ""
    StrCpy $ModelRoot "$LOCALAPPDATA"
  ${EndIf}
  StrCpy $ModelRoot "$ModelRoot\com.heterokb.desktop\models"
  ${If} $VisionChoice == ""
    StrCpy $VisionChoice ${BST_CHECKED}
    StrCpy $SpeechChoice ${BST_CHECKED}
    ${If} ${FileExists} "$ModelRoot\vision.disabled"
      StrCpy $VisionChoice ${BST_UNCHECKED}
    ${EndIf}
    ${If} ${FileExists} "$ModelRoot\speech.disabled"
      StrCpy $SpeechChoice ${BST_UNCHECKED}
    ${EndIf}
  ${EndIf}
  !insertmacro MUI_HEADER_TEXT "Hetero KB · 本地模型 / Local models" "选择要安装的模型 / Select models to install"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 0 100% 26u "安装时从 Hugging Face 和 GitHub 下载，已校验的模型将复用。$\r$\nVerified models will be reused. Downloads use Hugging Face and GitHub."
  Pop $0
  ${NSD_CreateCheckbox} 0 34u 100% 14u "E5 · 语义检索（必选） / Semantic search (required) · 487 MB"
  Pop $0
  ${NSD_Check} $0
  EnableWindow $0 0
  ${NSD_CreateCheckbox} 0 58u 100% 14u "SigLIP 2 · 视觉检索 / Visual search · 412 MB"
  Pop $VisionBox
  ${NSD_SetState} $VisionBox $VisionChoice
  ${NSD_CreateCheckbox} 0 82u 100% 14u "Whisper · 语音转写 / Speech transcription · 64 MB"
  Pop $SpeechBox
  ${NSD_SetState} $SpeechBox $SpeechChoice
  ${NSD_CreateLabel} 0 110u 100% 30u "稍后可在「通用设置」补装或启用可选模型。$\r$\nInstall or enable optional models later in General settings."
  Pop $0
  nsDialogs::Show
FunctionEnd

Function RememberModels
  ${NSD_GetState} $VisionBox $VisionChoice
  ${NSD_GetState} $SpeechBox $SpeechChoice
FunctionEnd

!macro InstallLocalModel NAME
  install_${NAME}:
  DetailPrint "Hetero KB · ${NAME} · 正在校验或下载 / Checking or downloading"
  nsExec::ExecToLog '"$INSTDIR\runtime\kb.exe" model-install ${NAME}'
  Pop $0
  ${If} $0 != "0"
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "${NAME} 下载或校验失败。重试，或取消剩余下载，稍后在「通用设置」继续。$\r$\n${NAME} download or verification failed. Retry or cancel remaining downloads and resume in General settings." IDRETRY install_${NAME}
    Goto model_setup_done
  ${EndIf}
!macroend

!macro StoreModelChoice NAME CHOICE
  ${If} ${CHOICE} == ${BST_CHECKED}
    Delete "$ModelRoot\${NAME}.disabled"
  ${Else}
    FileOpen $0 "$ModelRoot\${NAME}.disabled" w
    FileClose $0
  ${EndIf}
!macroend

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
  !insertmacro HkbPrepareRuntime
  !insertmacro PreserveLegacyModel $INSTDIR
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ; The installer owns these files. Keep a single copy outside the install directory.
  Delete "$INSTDIR\runtime\model\model.onnx"
  Delete "$INSTDIR\runtime\model\tokenizer.json"
  Delete "$INSTDIR\runtime\model\manifest.json"
  Delete "$INSTDIR\runtime\model\LICENSE"
  RMDir "$INSTDIR\runtime\model"
  ${If} $VisionChoice != ""
    CreateDirectory "$ModelRoot"
    !insertmacro StoreModelChoice vision $VisionChoice
    !insertmacro StoreModelChoice speech $SpeechChoice
    SetDetailsView show
    System::Call 'kernel32::SetEnvironmentVariable(t "KB_INSTALL_PROGRESS", t "1")'
    !insertmacro InstallLocalModel e5
    ${If} $VisionChoice == ${BST_CHECKED}
      !insertmacro InstallLocalModel vision
    ${EndIf}
    ${If} $SpeechChoice == ${BST_CHECKED}
      !insertmacro InstallLocalModel speech
    ${EndIf}
    model_setup_done:
    System::Call 'kernel32::SetEnvironmentVariable(t "KB_INSTALL_PROGRESS", p 0)'
  ${EndIf}
!macroend
