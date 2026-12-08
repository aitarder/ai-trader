# `binaries/` · servidor local que va dentro del instalador (S22)

Aquí deja el workflow `.github/workflows/app-instaladores.yml` el ejecutable `servidor-app` hecho con PyInstaller
(`product_api/sidecar.py`), con el sufijo del target que exige Tauri, p. ej. `servidor-app-x86_64-pc-windows-msvc.exe`.
Solo se usa al compilar con `--config src-tauri/tauri.sidecar.conf.json`; sin eso la app se compila como siempre.
Los ejecutables no se suben al repositorio (`.gitignore`).
