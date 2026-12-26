; Subtitle-Flash 桌面版 NSIS 当前用户安装器（多分卷数据版）
; 编译：makensis /DAPP_VERSION=... /DSRC_DIR=... /DSRC_DATA_DIR=... /DSRC_SHELL=... /DSRC_7ZA=... /DAPP_ICON=... /DAPP_SIZE_KB=... setup.nsi
; 必须用 UTF-8 BOM 保存（含中文 DetailPrint / MessageBox）。
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "WinMessages.nsh"
!include "StrFunc.nsh"
${Using:StrFunc} StrStr
${Using:StrFunc} UnStrStr
${Using:StrFunc} UnStrRep

!define APP_NAME "Subtitle-Flash"
!define APP_DISPLAY_NAME "Subtitle-Flash 字幕工作台"
!define APP_EXE "Subtitle-Flash.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Subtitle-Flash"
!define APP_REG_KEY "Software\Subtitle-Flash"
!define USER_DATA_DIR "$LOCALAPPDATA\Subtitle-Flash"
!define DATA_PREFIX "Subtitle-Flash-Data.7z"

!ifndef APP_VERSION
  !define APP_VERSION "0.1.0"
!endif
!ifndef OUT_DIR
  !define OUT_DIR "."
!endif
!ifndef SRC_DIR
  !define SRC_DIR "..\..\dist\desktop-staging"
!endif
!ifndef SRC_DATA_DIR
  !error "缺少 -DSRC_DATA_DIR=<数据分卷所在目录>"
!endif
!ifndef SRC_SHELL
  !error "缺少 -DSRC_SHELL=<Subtitle-Flash.exe 路径>"
!endif
!ifndef SRC_7ZA
  !define SRC_7ZA "7za.exe"
!endif
!ifndef APP_ICON
  !define APP_ICON "..\..\desktop\src-tauri\icons\icon.ico"
!endif
!ifndef APP_SIZE_KB
  !define APP_SIZE_KB "6000000"
!endif

Name "${APP_DISPLAY_NAME}"
OutFile "${OUT_DIR}\${APP_NAME}-Setup-v${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP_NAME}"
InstallDirRegKey HKCU "${APP_REG_KEY}" "InstallDir"
RequestExecutionLevel user
SetCompressor lzma
CRCCheck on
BrandingText "${APP_NAME}"

Var StartMenuFolder
Var TOOLSDIR
Var KEEP_DATA

; FAM-08：把安装结果写回更新助手；没有结果文件视为失败并回滚。
Function WriteUpdateResult
  Pop $1
  ReadEnvStr $0 "FAMILY_UPDATE_RESULT"
  StrCmp $0 "" done
  FileOpen $9 "$0" w
  StrCmp $1 "1" success
  FileWrite $9 '{"success":false,"exit_code":1,"version":"${APP_VERSION}"}'
  Goto close
  success:
  FileWrite $9 '{"success":true,"exit_code":0,"version":"${APP_VERSION}"}'
  close:
  FileClose $9
  done:
FunctionEnd

Function .onInstFailed
  Push "0"
  Call WriteUpdateResult
FunctionEnd

; ---------- 终止运行中的壳与 Python 子进程 ----------
!macro KillRunning
  DetailPrint "检测到 ${APP_NAME} 可能正在运行，正在终止..."
  nsExec::ExecToLog 'taskkill /f /im ${APP_EXE} /T'
  Pop $0
  Sleep 1500
!macroend

; ---------- 全局 CLI 的 PATH 注册（HKCU，幂等） ----------
!macro AddToUserPath
  ReadRegStr $0 HKCU "Environment" "Path"
  ; 两端补 ; 后按完整段匹配，避免把 <INSTDIR>-Other 当成已注册
  StrCpy $5 ";$0;"
  ${StrStr} $1 "$5" ";$INSTDIR;"
  ${If} $1 == ""
    ${If} $0 == ""
      WriteRegExpandStr HKCU "Environment" "Path" "$INSTDIR"
    ${Else}
      StrCpy $2 "$0" 1 -1
      ${If} $2 == ";"
        WriteRegExpandStr HKCU "Environment" "Path" "$0$INSTDIR"
      ${Else}
        WriteRegExpandStr HKCU "Environment" "Path" "$0;$INSTDIR"
      ${EndIf}
    ${EndIf}
    SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "Environment" /TIMEOUT=5000
    DetailPrint "已把 $INSTDIR 加入当前用户 PATH"
  ${EndIf}
!macroend

Function un.RemoveFromUserPath
  ReadRegStr $0 HKCU "Environment" "Path"
  StrCpy $5 ";$0;"
  ${UnStrStr} $1 "$5" ";$INSTDIR;"
  ${If} $1 != ""
    ${UnStrRep} $2 "$5" ";$INSTDIR;" ";"
    ${UnStrRep} $3 "$2" ";;" ";"
    StrCpy $4 "$3" 1
    ${If} $4 == ";"
      StrCpy $3 "$3" "" 1
    ${EndIf}
    StrCpy $4 "$3" 1 -1
    ${If} $4 == ";"
      StrCpy $3 "$3" -1
    ${EndIf}
    WriteRegExpandStr HKCU "Environment" "Path" "$3"
    SendMessage ${HWND_BROADCAST} ${WM_SETTINGCHANGE} 0 "Environment" /TIMEOUT=5000
    DetailPrint "已从当前用户 PATH 精确移除 $INSTDIR"
  ${EndIf}
FunctionEnd

; ---------- MUI 页面 ----------
!define MUI_ABORTWARNING
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${SRC_DIR}\app\LICENSE"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_STARTMENU "Application" $StartMenuFolder
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "立即运行 ${APP_DISPLAY_NAME}"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; ---------- 安装 ----------
Section "${APP_DISPLAY_NAME}" SEC_APP
  StrCpy $TOOLSDIR "$TEMP\subtitle-flash-installer"
  RMDir /r "$TOOLSDIR"
  CreateDirectory "$TOOLSDIR"

  !insertmacro KillRunning

  SetOutPath "$TOOLSDIR"
  File /oname=7za.exe "${SRC_7ZA}"

  ; 数据分卷与 Setup 同目录分发（多分卷无法安全内嵌进单 exe）
  ${IfNot} ${FileExists} "$EXEDIR\${DATA_PREFIX}.001"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "缺少数据卷 ${DATA_PREFIX}.001。$\r$\n请将 ${APP_NAME}-Data.7z.001..NNN 与安装程序放在同一目录后重试。"
    ${EndIf}
    Abort
  ${EndIf}

  CreateDirectory "$INSTDIR"
  DetailPrint "正在复制并解压应用、运行时与 FFmpeg（视磁盘速度约需 2-6 分钟）..."
  CopyFiles "$EXEDIR\${DATA_PREFIX}.*" "$INSTDIR"
  ${IfNot} ${FileExists} "$INSTDIR\${DATA_PREFIX}.001"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "数据卷复制失败，请检查磁盘空间与文件完整性（SHA256SUMS）。"
    ${EndIf}
    Abort
  ${EndIf}

  ExecWait '"$TOOLSDIR\7za.exe" x "$INSTDIR\${DATA_PREFIX}.001" -o"$INSTDIR" -y -bso0 -bsp0' $0
  Delete "$INSTDIR\${DATA_PREFIX}.001"
  Delete "$INSTDIR\${DATA_PREFIX}.002"
  Delete "$INSTDIR\${DATA_PREFIX}.003"
  Delete "$INSTDIR\${DATA_PREFIX}.004"
  Delete "$INSTDIR\${DATA_PREFIX}.005"
  Delete "$INSTDIR\${DATA_PREFIX}.006"
  Delete "$INSTDIR\${DATA_PREFIX}.007"
  Delete "$INSTDIR\${DATA_PREFIX}.008"
  Delete "$INSTDIR\${DATA_PREFIX}.009"
  Delete "$INSTDIR\${DATA_PREFIX}.010"
  Delete "$INSTDIR\${DATA_PREFIX}.011"
  Delete "$INSTDIR\${DATA_PREFIX}.012"
  Delete "$TOOLSDIR\7za.exe"
  ${If} $0 != 0
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "数据解压失败（7z 错误码 $0）。请检查磁盘空间与数据卷完整性（SHA256SUMS）。"
    ${EndIf}
    Abort
  ${EndIf}

  ; 壳 exe（数据卷只含 app/，不含壳）
  SetOutPath "$INSTDIR"
  File /oname=${APP_EXE} "${SRC_SHELL}"
  ${IfNot} ${FileExists} "$INSTDIR\${APP_EXE}"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "安装异常：未找到 ${APP_EXE}。"
    ${EndIf}
    Abort
  ${EndIf}
  ${IfNot} ${FileExists} "$INSTDIR\app\runtime\python.exe"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "安装异常：运行时 app\runtime\python.exe 缺失。"
    ${EndIf}
    Abort
  ${EndIf}

  ; 全局 CLI shim（subtitle.cmd）与当前用户 PATH
  SetOutPath "$INSTDIR"
  File /oname=subtitle.cmd "${SRC_DIR}\app\scripts\installer\subtitle.cmd"
  !insertmacro AddToUserPath

  ; 用户数据目录（模型/数据/日志）安装期创建，覆盖安装保留
  CreateDirectory "${USER_DATA_DIR}"
  CreateDirectory "${USER_DATA_DIR}\models"
  CreateDirectory "${USER_DATA_DIR}\data"
  CreateDirectory "${USER_DATA_DIR}\data\uploads"
  CreateDirectory "${USER_DATA_DIR}\logs"

  ; 快捷方式（桌面 + 开始菜单）
  !insertmacro MUI_STARTMENU_WRITE_BEGIN Application
    CreateDirectory "$SMPROGRAMS\$StartMenuFolder"
    CreateShortcut "$SMPROGRAMS\$StartMenuFolder\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  !insertmacro MUI_STARTMENU_WRITE_END
  CreateShortcut "$DESKTOP\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortcut "$SMPROGRAMS\$StartMenuFolder\Subtitle-Flash CLI.lnk" "$SYSDIR\cmd.exe" '/k "$INSTDIR\subtitle.cmd" --help'

  ; HKCU 注册
  WriteRegStr HKCU "${APP_REG_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_DISPLAY_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "ReSerendipity"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" ${APP_SIZE_KB}

  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; ---------- 自更新第 7 步：安装完自动拉起应用 ----------
  ; 应用内更新器以 `/S /RELAUNCH` 启动本安装包；自写 NSIS 不认 Tauri 的 /ARGS，
  ; 因此在这里检测自定义标志并在装完后 Exec 主程序（路径含空格必须加引号）。
  ${StrStr} $0 "$CMDLINE" "/RELAUNCH"
  ${If} $0 != ""
    DetailPrint "更新安装完成，正在重新启动 ${APP_DISPLAY_NAME}…"
    Exec '"$INSTDIR\${APP_EXE}"'
    Push "1"
    Call WriteUpdateResult
  ${EndIf}
  RMDir /r "$TOOLSDIR"
SectionEnd

; ---------- 版本信息 ----------
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_DISPLAY_NAME}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "FileDescription" "${APP_DISPLAY_NAME} 安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "CompanyName" "ReSerendipity"
VIAddVersionKey "LegalCopyright" "Copyright (C) 2026 ReSerendipity"

; ---------- 卸载 ----------
Section "Uninstall"
  !insertmacro KillRunning

  Delete "$DESKTOP\${APP_DISPLAY_NAME}.lnk"
  !insertmacro MUI_STARTMENU_GETFOLDER Application $StartMenuFolder
  Delete "$SMPROGRAMS\$StartMenuFolder\${APP_DISPLAY_NAME}.lnk"
  Delete "$SMPROGRAMS\$StartMenuFolder\Subtitle-Flash CLI.lnk"
  Call un.RemoveFromUserPath
  RMDir "$SMPROGRAMS\$StartMenuFolder"

  DeleteRegKey HKCU "${APP_REG_KEY}"
  DeleteRegKey HKCU "${UNINST_KEY}"

  ; 保留用户数据：静默卸载默认保留（/SD IDYES），交互卸载默认答「是」
  StrCpy $KEEP_DATA "1"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON1 \
    "是否保留用户数据（模型权重、上传数据与日志）？$\r$\n选择「是」保留，选择「否」一并删除 ${USER_DATA_DIR}。" \
    /SD IDYES IDYES subtitle_flash_keep_data
  StrCpy $KEEP_DATA "0"
  subtitle_flash_keep_data:

  ; 只删程序：app/ 代码与 runtime、壳 exe、卸载器
  RMDir /r "$INSTDIR\app"
  Delete "$INSTDIR\${APP_EXE}"
  Delete "$INSTDIR\uninstall.exe"
  RMDir /r "$INSTDIR"
  StrCpy $R0 0
  ${DoWhile} ${FileExists} "$INSTDIR\${APP_EXE}"
    IntOp $R0 $R0 + 1
    ${If} $R0 >= 15
      ${Break}
    ${EndIf}
    Sleep 1000
    Delete "$INSTDIR\${APP_EXE}"
  ${Loop}

  ${If} $KEEP_DATA == "0"
    DetailPrint "按用户选择删除用户数据：${USER_DATA_DIR}"
    RMDir /r "${USER_DATA_DIR}"
  ${Else}
    DetailPrint "已保留用户数据：${USER_DATA_DIR}"
  ${EndIf}

  ; 兜底：卸载器退出后延迟清理仍被句柄占用的安装目录
  nsExec::Exec 'cmd /c ping -n 4 127.0.0.1 >nul & rd /s /q "$INSTDIR"'
  Pop $0
SectionEnd
