; Ganchos del instalador NSIS de Windows (Tauri los inserta en el instalador).
; Antes de instalar o desinstalar cierra la app, el servidor local (servidor-app.exe) y el motor, que es el mismo
; ejecutable lanzado con "-m engine.live". Si siguen vivos, el instalador no puede sustituir servidor-app.exe
; ("Error opening file for writing"), como pasó en la Surface al pasar a la 0.3.4. Sirve igual para la
; actualización automática que para instalar a mano encima. IB Gateway no se toca: la app nueva lo reutiliza.
;
; La app, la primera: vuelve a arrancar el servidor si se cae (lib.rs, servidor_caido) y, abierta, lo haría a mitad de
; la instalación. Sin /T: al actualizarse sola, el instalador es hijo suyo.

!macro AITRADER_CERRAR_TODO
  nsExec::Exec 'taskkill /F /IM "${MAINBINARYNAME}.exe"'
  Pop $0
  nsExec::Exec 'taskkill /F /T /IM servidor-app.exe'
  Pop $0
  ; Windows tarda un momento en soltar el archivo tras cerrar el proceso.
  Sleep 2000
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro AITRADER_CERRAR_TODO
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro AITRADER_CERRAR_TODO
!macroend
