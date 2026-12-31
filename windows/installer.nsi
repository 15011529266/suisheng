; SuiSheng-Setup.exe and, with -DSMALL, SuiSheng-Update.exe, made by windows/package.py. For one user, without administrator rights.
;   /S          install without questions, does not open the program
;   /UPDATE     started by the program itself: only shows how far it is, then opens the program again
;   /D=C:\path  other folder (last argument, without quotes)
; SuiSheng-Update.exe has no Python and no speech model in it. It only goes onto an installation that has the right ones.
; Everything is unpacked next to the old files first and then changes places with them. If that fails, the old version stays.
Unicode true
!ifdef BITS64
  Target amd64-unicode ; Wine without 32-bit support can only run this one
!endif
!include MUI2.nsh
!include LogicLib.nsh
!include WinVer.nsh
!include x64.nsh
!include FileFunc.nsh

Var Updating ; 1: started by the program
Var Failed   ; 1: the old version has to stay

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
!define MUI_PAGE_CUSTOMFUNCTION_PRE NotForAnUpdate
!insertmacro MUI_PAGE_DIRECTORY
!define MUI_PAGE_HEADER_TEXT "正在安装随声"
!define MUI_PAGE_HEADER_SUBTEXT "装好以后设置和历史都还在。"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "随声装好了"
!define MUI_FINISHPAGE_TEXT "打开后，屏幕底部会出现一条悬浮条。选一个模型，再按 Ctrl+空格 就能说话操作电脑。"
!define MUI_FINISHPAGE_RUN "$INSTDIR\SuiSheng.exe"
!define MUI_FINISHPAGE_RUN_TEXT "现在打开随声"
!define MUI_PAGE_CUSTOMFUNCTION_PRE NotForAnUpdate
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
  StrCpy $Updating 0
  StrCpy $Failed 0
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/UPDATE" $1
  ${IfNot} ${Errors}
    StrCpy $Updating 1
    SetAutoClose true
  ${EndIf}
!ifdef SMALL
  StrCpy $1 ""
  ClearErrors
  FileOpen $0 "$INSTDIR\runtime.txt" r
  ${IfNot} ${Errors}
    FileRead $0 $1 64
    FileClose $0
  ${EndIf}
  ${If} $1 != "${RUNTIME}"
    MessageBox MB_OK|MB_ICONSTOP "这是随声的更新包，只能更新已经装好的随声，而且版本要对得上。请下载 SuiSheng-Setup.exe。" /SD IDOK
    SetErrorLevel 6
    Abort
  ${EndIf}
!endif
FunctionEnd

Function NotForAnUpdate
  ${If} $Updating == 1
    Abort
  ${EndIf}
FunctionEnd

Function .onInstSuccess
  ${If} $Updating == 1
    Exec '"$INSTDIR\SuiSheng.exe" --after-update'
  ${EndIf}
FunctionEnd

Function OldVersionAgain
  ${If} $Updating == 1
  ${AndIf} ${FileExists} "$INSTDIR\SuiSheng.exe"
    Exec '"$INSTDIR\SuiSheng.exe" --update-failed'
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
      MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "随声还开着。请在悬浮条的“更多”里点“退出随声”，或关掉它的提示窗口，再点“重试”。" /SD IDCANCEL IDRETRY +4
      RMDir /r "$INSTDIR\.new"
      SetErrorLevel 4
      Quit
    ${Loop}
    Sleep 300
  ${EndIf}
!macroend

; Everything that the installer puts there. Other files in the folder stay.
!macro EachPart WHAT
!ifndef SMALL
  !insertmacro ${WHAT} "python"
  !insertmacro ${WHAT} "models\sensevoice"
  !insertmacro ${WHAT} "models\silero_vad.onnx"
!endif
  !insertmacro ${WHAT} "src"
  !insertmacro ${WHAT} "windows"
  !insertmacro ${WHAT} "assets"
  !insertmacro ${WHAT} "licenses"
  !insertmacro ${WHAT} "LICENSE.txt"
  !insertmacro ${WHAT} "NOTICE.txt"
  !insertmacro ${WHAT} "SuiSheng.exe"
  !insertmacro ${WHAT} "runtime.txt"
!macroend

; Moves one part. Virus scanners look at new files for a while and keep them, so it is tried for up to ten seconds.
!macro Move FROM TO
  ${If} $Failed == 0
  ${AndIf} ${FileExists} "${FROM}"
    StrCpy $1 0
    ${Do}
      ClearErrors
      Rename "${FROM}" "${TO}"
      ${IfNot} ${Errors}
        ${ExitDo}
      ${EndIf}
      IntOp $1 $1 + 1
      ${If} $1 > 40
        StrCpy $Failed 1
        ${ExitDo}
      ${EndIf}
      Sleep 250
    ${Loop}
  ${EndIf}
!macroend
!macro PutAway PART
  !insertmacro Move "$INSTDIR\${PART}" "$INSTDIR\.old\${PART}"
!macroend
!macro PutInPlace PART
  !insertmacro Move "$INSTDIR\.new\${PART}" "$INSTDIR\${PART}"
!macroend
!macro PutBack PART
  ${If} ${FileExists} "$INSTDIR\.old\${PART}"
    ${If} ${FileExists} "$INSTDIR\${PART}"
      Rename "$INSTDIR\${PART}" "$INSTDIR\.new\${PART}"
    ${EndIf}
    Rename "$INSTDIR\.old\${PART}" "$INSTDIR\${PART}"
  ${EndIf}
!macroend

!macro RemoveFiles
  RMDir /r "$INSTDIR\.new"
  RMDir /r "$INSTDIR\.old"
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
  Delete "$INSTDIR\runtime.txt"
  Delete "$INSTDIR\SuiSheng.exe"
!macroend

; With only the name of the folder, File /r would also take every other folder with this name, however deep.
!macro Unpack PART
  SetOutPath "$INSTDIR\.new\${PART}"
  File /r "${SOURCE}/${PART}/*"
!macroend

Section "随声"
  RMDir /r "$INSTDIR\.new"
  ClearErrors
!ifndef SMALL
  !insertmacro Unpack "python"
  !insertmacro Unpack "models"
!endif
  !insertmacro Unpack "src"
  !insertmacro Unpack "windows"
  !insertmacro Unpack "assets"
  !insertmacro Unpack "licenses"
  SetOutPath "$INSTDIR\.new"
  File "${SOURCE}/LICENSE.txt"
  File "${SOURCE}/NOTICE.txt"
  File "${SOURCE}/runtime.txt"
  File "${SOURCE}/SuiSheng.exe"
  ${If} ${Errors}
    SetOutPath "$INSTDIR"
    RMDir /r "$INSTDIR\.new"
    ${If} $Updating == 0
      MessageBox MB_OK|MB_ICONSTOP "有文件没写进去。请确认磁盘有 1.5 GB 空间，再运行一次安装包。" /SD IDOK
    ${EndIf}
    Call OldVersionAgain
    SetErrorLevel 5
    Quit
  ${EndIf}
  SetOutPath "$INSTDIR"
  !insertmacro CloseProgram
  RMDir /r "$INSTDIR\.old"
  CreateDirectory "$INSTDIR\.old\models"
  CreateDirectory "$INSTDIR\models"
  !insertmacro EachPart PutAway
  !insertmacro EachPart PutInPlace
  ${If} $Failed == 1
    !insertmacro EachPart PutBack
    RMDir /r "$INSTDIR\.new"
    RMDir /r "$INSTDIR\.old"
    ${If} $Updating == 0
      MessageBox MB_OK|MB_ICONSTOP "随声的文件正在被别的程序使用，换不了。重启电脑后再运行一次安装包。" /SD IDOK
    ${EndIf}
    Call OldVersionAgain
    SetErrorLevel 7
    Quit
  ${EndIf}
  RMDir /r "$INSTDIR\.new"
  RMDir /r "$INSTDIR\.old"
  ClearErrors
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  ${If} $Updating == 0 ; who has deleted a shortcut does not want it back with every update
    CreateShortcut "$SMPROGRAMS\随声.lnk" "$INSTDIR\SuiSheng.exe" "" "$INSTDIR\assets\SuiSheng.ico"
    CreateShortcut "$DESKTOP\随声.lnk" "$INSTDIR\SuiSheng.exe" "" "$INSTDIR\assets\SuiSheng.ico"
  ${EndIf}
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
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "SuiSheng"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "SuiSheng"
  RMDir /r "$LOCALAPPDATA\SuiSheng\models" ; fetched by the program, more than 1 GB; it can fetch them again
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "设置、历史和日志要一起删掉吗？$\n以后还想再装的话，点“否”。" /SD IDNO IDNO keep
    RMDir /r "$LOCALAPPDATA\SuiSheng"
  keep:
SectionEnd
