; The Windows installer of Marionette Rune (tools/package/windows.sh).
;
; For the current user, with no administrator rights, as the Electron installer. The person can
; choose the folder. Settings and chats stay on uninstall: they are not in the install folder.
;
; Silent use:
;   Setup.exe /S [/PID=<process id>] [/RUN] [/D=<folder>]
;     /PID  waits until that process ends (the update of a running app)
;     /RUN  starts the app after the install
;     /D    the folder, last, with no quotes (an NSIS rule)
;   Setup.exe --updated [--force-run]
;     The call of the Electron updater: no questions, and with --force-run a start of the app.
;   Uninstall.exe /S
;
; Exit code 2: a file of the app stayed in use.

Unicode true
!ifdef FAST
  SetCompressor zlib
!else
  SetCompressor /SOLID lzma
  SetCompressorDictSize 64
!endif
RequestExecutionLevel user
ManifestDPIAware true

!include MUI2.nsh
!include FileFunc.nsh
!include LogicLib.nsh
!include x64.nsh

!ifdef SHIP
  ; It takes the place of the Electron app (docs/switch.md).
  !define NAME "Marionette"
  !define ID "com.marionette.app"
  ; The key of the Electron installer: the UUID that electron-builder makes from its app id.
  !define OLD_KEY "Software\31b18f08-d651-528a-b344-a4abb5540f76"
  !define OLD_UNINSTALLER "Uninstall Marionette.exe"
!else
  !define NAME "Marionette Rune"
  !define ID "gg.puppetmaster.marionette-rune"
!endif
!define UNINST "Software\Microsoft\Windows\CurrentVersion\Uninstall\${ID}"

Name "${NAME}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\${NAME}"
InstallDirRegKey HKCU "Software\${ID}" "InstallDir"
BrandingText "${NAME} ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "FileDescription" "${NAME} Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "professorpalmer"

!define MUI_ICON "${STAGE}\icon.ico"
!define MUI_UNICON "${STAGE}\icon.ico"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\marionette.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Var Run
!ifdef SHIP
  Var Old
  Var OldAll
!endif

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "${NAME} needs 64-bit Windows." /SD IDOK
    Abort
  ${EndIf}
  StrCpy $Run 0
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/RUN" $1
  ${IfNot} ${Errors}
    StrCpy $Run 1
  ${EndIf}
  ClearErrors
  ${GetOptions} $0 "/PID=" $1
  ${IfNot} ${Errors}
    ; SYNCHRONIZE. 30 s: the app stops its backend for 8 s at most.
    System::Call 'kernel32::OpenProcess(i 0x00100000, i 0, i r1) p .r2'
    ${If} $2 P<> 0
      System::Call 'kernel32::WaitForSingleObject(p r2, i 30000) i .r3'
      System::Call 'kernel32::CloseHandle(p r2)'
    ${EndIf}
  ${EndIf}
!ifdef SHIP
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "--updated" $1
  ${IfNot} ${Errors}
    SetSilent silent
  ${EndIf}
  ClearErrors
  ${GetOptions} $0 "--force-run" $1
  ${IfNot} ${Errors}
    StrCpy $Run 1
  ${EndIf}
  ReadRegStr $Old HKCU "${OLD_KEY}" "InstallLocation"
  SetRegView 64
  ReadRegStr $OldAll HKLM "${OLD_KEY}" "InstallLocation"
  SetRegView lastused
  ; The folder of the old app, when the person had chosen one. Not over a /D of this call.
  ${If} $Old != ""
  ${AndIf} $INSTDIR == "$LOCALAPPDATA\Programs\${NAME}"
    StrCpy $INSTDIR $Old
  ${EndIf}
!endif
FunctionEnd

; The end of a failed silent update: the app that is still there starts again. $0 is the reason.
Function GiveUp
  FileOpen $1 "$TEMP\marionette-setup.log" w
  FileWrite $1 "${VERSION}: $0$\r$\n"
  FileClose $1
  SetErrorLevel 2
  StrCpy $1 "$INSTDIR\marionette.exe"
!ifdef SHIP
  ${If} $Old != ""
  ${AndIf} ${FileExists} "$Old\Marionette.exe"
    StrCpy $1 "$Old\Marionette.exe"
  ${EndIf}
!endif
  ${If} $Run == 1
  ${AndIf} ${FileExists} $1
    Exec '"$1"'
  ${EndIf}
  Quit
FunctionEnd

!ifdef SHIP
; Removes the Electron app with its own uninstaller. Its settings and the chats stay. With
; --updated that uninstaller puts everything back when a file is in use.
Function RemoveOld
  ${If} $Old != ""
  ${AndIf} ${FileExists} "$Old\${OLD_UNINSTALLER}"
    ; From a copy: the uninstaller moves each file of the folder, and a running program holds its own file.
    InitPluginsDir
    CopyFiles /SILENT "$Old\${OLD_UNINSTALLER}" "$PLUGINSDIR\old-uninstaller.exe"
    StrCpy $2 0
    ${Do}
      ClearErrors
      ExecWait '"$PLUGINSDIR\old-uninstaller.exe" /S /KEEP_APP_DATA /currentuser --updated --keep-shortcuts _?=$Old' $0
      ${If} ${Errors}
        StrCpy $0 "not started"
      ${EndIf}
      ${If} $0 == 0
        ${ExitDo}
      ${EndIf}
      IntOp $2 $2 + 1
      ${If} $2 == 5
        StrCpy $0 "the old uninstaller: $0"
        Call GiveUp
      ${EndIf}
      Sleep 1000
    ${Loop}
  ${EndIf}
  ${If} $OldAll != ""
  ${AndIf} ${FileExists} "$OldAll\${OLD_UNINSTALLER}"
    ; An install for all users: Windows asks for permission.
    ExecShellWait "runas" "$OldAll\${OLD_UNINSTALLER}" "/S /allusers --updated _?=$OldAll"
    ${If} ${FileExists} "$OldAll\resources\app.asar"
      StrCpy $Old $OldAll
      StrCpy $0 "the old uninstaller for all users"
      Call GiveUp
    ${EndIf}
  ${EndIf}
FunctionEnd
!endif

; Waits until no program holds the app files. The browser engine ends some time after the app.
; `IfErrors` clears the error flag, so each test goes to a label at once.
!macro WAIT_UNLOCKED UN
Function ${UN}WaitUnlocked
  StrCpy $0 0
  again:
    IfFileExists "$INSTDIR\marionette.exe" 0 free
    ClearErrors
    FileOpen $1 "$INSTDIR\marionette.exe" a
    IfErrors held
    FileClose $1
    IfFileExists "$INSTDIR\speech-local.exe" 0 engine
    ClearErrors
    FileOpen $1 "$INSTDIR\speech-local.exe" a
    IfErrors held
    FileClose $1
  engine:
    IfFileExists "$INSTDIR\OpenCode Browser Engine\libcef.dll" 0 free
    ClearErrors
    FileOpen $1 "$INSTDIR\OpenCode Browser Engine\libcef.dll" a
    IfErrors held
    FileClose $1
  free:
    Return
  held:
    IntOp $0 $0 + 1
    IntCmp $0 60 0 0 ask
    Sleep 500
    Goto again
  ask:
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Close ${NAME}, then press Retry." /SD IDCANCEL IDRETRY retry
    !if "${UN}" == ""
      StrCpy $0 "a file of the app stayed in use"
      Call GiveUp
    !endif
    SetErrorLevel 2
    Quit
  retry:
    StrCpy $0 0
    Goto again
FunctionEnd
!macroend
!insertmacro WAIT_UNLOCKED ""
!insertmacro WAIT_UNLOCKED "un."

Section "Install"
  Call WaitUnlocked
!ifdef SHIP
  Call RemoveOld
!endif
  ; No file of an older engine stays beside the new one.
  RMDir /r "$INSTDIR\OpenCode Browser Engine"
  SetOverwrite on
  SetOutPath "$INSTDIR"
  File /r "${STAGE}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\marionette.exe" "" "$INSTDIR\icon.ico"
  ; An update does not bring back a desktop shortcut that the person deleted.
  ReadRegStr $0 HKCU "Software\${ID}" "InstallDir"
!ifdef SHIP
  ; The Electron app had one, unless the person deleted it.
  ${If} $Old$OldAll != ""
  ${AndIfNot} ${FileExists} "$DESKTOP\${NAME}.lnk"
    StrCpy $0 "no"
  ${EndIf}
!endif
  ${If} $0 == ""
    CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\marionette.exe" "" "$INSTDIR\icon.ico"
  ${EndIf}
  WriteRegStr HKCU "Software\${ID}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${UNINST}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST}" "Publisher" "professorpalmer"
  WriteRegStr HKCU "${UNINST}" "DisplayIcon" "$INSTDIR\icon.ico"
  WriteRegStr HKCU "${UNINST}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINST}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINST}" "EstimatedSize" $0
SectionEnd

Function .onInstSuccess
  ${If} $Run == 1
    SetOutPath "$INSTDIR"
    Exec '"$INSTDIR\marionette.exe"'
  ${EndIf}
FunctionEnd

Section "Uninstall"
  Call un.WaitUnlocked
  ; Only files of the installer: a person can choose a folder that holds other things.
  RMDir /r "$INSTDIR\OpenCode Browser Engine"
  Delete "$INSTDIR\marionette.exe"
  Delete "$INSTDIR\speech-local.exe"
  Delete "$INSTDIR\version.txt"
  Delete "$INSTDIR\icon.ico"
  Delete "$INSTDIR\vcruntime140.dll"
  Delete "$INSTDIR\vcruntime140_1.dll"
  Delete "$INSTDIR\msvcp140.dll"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\${NAME}.lnk"
  Delete "$DESKTOP\${NAME}.lnk"
  ; The folder of the updater (features/updater/src/windows.rs): one name for both flavors.
  RMDir /r "$LOCALAPPDATA\gg.puppetmaster.marionette-rune\updates"
  RMDir "$LOCALAPPDATA\gg.puppetmaster.marionette-rune"
  DeleteRegKey HKCU "${UNINST}"
  DeleteRegKey HKCU "Software\${ID}"
SectionEnd
