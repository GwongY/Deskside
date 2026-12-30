; The background bot is a second copy of secretary-backend.exe that keeps running when the window is closed, so its
; file is in use. Close it before an update or an uninstall can replace or remove the file. The app starts the bot
; again by itself the next time it opens, if it was on.
!macro NSIS_HOOK_PREINSTALL
  nsExec::Exec 'taskkill /F /T /IM secretary-backend.exe'
  Pop $0
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  nsExec::Exec 'taskkill /F /T /IM secretary-backend.exe'
  Pop $0
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; an update runs the old uninstaller too: keep "start at sign-in" then
  ${If} $UpdateMode <> 1
    Delete "$SMSTARTUP\Deskside background.cmd"
    Delete "$SMSTARTUP\Deskside Chrome.cmd"
    Delete "$SMSTARTUP\Campus Secretary background.cmd"
    Delete "$SMSTARTUP\Campus Secretary Chrome.cmd"
  ${EndIf}
!macroend
