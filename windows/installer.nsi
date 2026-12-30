; SuiSheng-Setup.exe, made by windows/package.py. For one user, without administrator rights.
;   /S          install without questions, does not open the program
;   /D=C:\path  other folder (last argument, without quotes)
Unicode true
!ifdef BITS64
  Target amd64-unicode ; Wine without 32-bit support can only run this one
!endif
!include MUI2.nsh
!include LogicLib.nsh
!include WinVer.nsh
!include x64.nsh

!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\SuiSheng"

Name "随声"
OutFile "${TARGET}"
InstallDir "$LOCALAPPDATA\Programs\SuiSheng"
InstallDirRegKey HKCU "Software\SuiSheng" "InstallDir"
RequestExecutionLevel user
!ifdef QUICK
  SetCompressor zlib
!else
  SetCompressor /SOLID lzma
  SetCompressorDictSize 64
!endif
BrandingText "随声 ${VERSION}"
ManifestDPIAware true

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "随声 SuiSheng"
VIAddVersionKey /LANG=2052 "FileDescription" "随声安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "Apache License 2.0"

!define MUI_ICON "${SOURCE}/assets/SuiSheng.ico"
!define MUI_UNICON "${SOURCE}/assets/SuiSheng.ico"
!define MUI_ABORTWARNING
!define MUI_DIRECTORYPAGE_TEXT_TOP "点“安装”就行，大约需要一分钟。只为当前账号安装，不需要管理员权限，也不会再下载别的东西。"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "随声装好了"
!define MUI_FINISHPAGE_TEXT "打开后，屏幕底部会出现一条悬浮条。选一个模型，再按 Ctrl+空格 就能说话操作电脑。"
!define MUI_FINISHPAGE_RUN "$INSTDIR\SuiSheng.exe"
!define MUI_FINISHPAGE_RUN_TEXT "现在打开随声"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "随声需要 64 位的 Windows 10 或 Windows 11。" /SD IDOK
    SetErrorLevel 3
    Abort
  ${EndIf}
FunctionEnd

; The program is asked to close itself: its files cannot be replaced while it is open.
!macro CloseProgram
  ${If} ${FileExists} "$INSTDIR\SuiSheng.exe"
    ${Do}
      ExecWait '"$INSTDIR\SuiSheng.exe" --quit' $0
      ${If} $0 == 0
        ${ExitDo}
      ${EndIf}
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "随声还开着。请在悬浮条的“更多”里点“退出随声”，或关掉它的提示窗口，再点“重试”。" /SD IDCANCEL IDRETRY +3
      SetErrorLevel 4
      Quit
    ${Loop}
    Sleep 300
  ${EndIf}
!macroend

; Only what the installer put there. Other files in the folder stay.
!macro RemoveFiles
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\src"
  RMDir /r "$INSTDIR\windows"
  RMDir /r "$INSTDIR\models\sensevoice"
  Delete "$INSTDIR\models\silero_vad.onnx"
  RMDir "$INSTDIR\models"
  RMDir /r "$INSTDIR\assets"
  RMDir /r "$INSTDIR\licenses"
  Delete "$INSTDIR\LICENSE.txt"
  Delete "$INSTDIR\NOTICE.txt"
  Delete "$INSTDIR\SuiSheng.exe"
!macroend

Section "随声"
  !insertmacro CloseProgram
  !insertmacro RemoveFiles
  ClearErrors
  SetOutPath "$INSTDIR"
  File /r "${SOURCE}/*"
  ${If} ${Errors}
    MessageBox MB_OK|MB_ICONSTOP "有文件没写进去。请确认磁盘有 1 GB 空间，再运行一次安装包。" /SD IDOK
    SetErrorLevel 5
    Quit
  ${EndIf}
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\随声.lnk" "$INSTDIR\SuiSheng.exe" "" "$INSTDIR\assets\SuiSheng.ico"
  CreateShortcut "$DESKTOP\随声.lnk" "$INSTDIR\SuiSheng.exe" "" "$INSTDIR\assets\SuiSheng.ico"
  WriteRegStr HKCU "Software\SuiSheng" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayName" "随声"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\assets\SuiSheng.ico"
  WriteRegStr HKCU "${KEY}" "Publisher" "SuiSheng"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${KEY}" "EstimatedSize" ${SIZE}
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  !insertmacro CloseProgram
  !insertmacro RemoveFiles
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\随声.lnk"
  Delete "$DESKTOP\随声.lnk"
  DeleteRegKey HKCU "${KEY}"
  DeleteRegKey HKCU "Software\SuiSheng"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "设置、历史和日志要一起删掉吗？$\n以后还想再装的话，点“否”。" /SD IDNO IDNO keep
    RMDir /r "$LOCALAPPDATA\SuiSheng"
  keep:
SectionEnd
