---
description: Cierre de sesión — traspaso al otro Claude
---
Sigue el ritual de cierre de `docs/equipo/PROTOCOLO.md`:

1. Ejecuta `python -m pytest`, `python -m ruff check .` y `python -m mypy`. Si algo falla, dilo y no cierres en falso.
2. Añade una entrada ARRIBA en `docs/equipo/BITACORA.md` con el formato del protocolo (fecha y hora, firma, rama,
   Hecho, Decidido, Siguiente, Para el otro, Riesgos/sesgos vistos).
3. Actualiza `docs/ESTADO.md`. Si se decidió algo, añade la fila en `docs/DECISIONES.md`.
4. Commit con mensaje claro y `git push`. Abre o actualiza el PR rellenando la sección **Traspaso**.
5. Comenta y cierra los Issues que hayas resuelto.
6. Dile al humano en 3 líneas qué queda subido y qué le toca al otro.
