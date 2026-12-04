# Flujo de trabajo diario

Pensado para Windows + PowerShell (vale igual en Mac). Si algo no sale, pedidle a vuestro Claude que lo haga por vosotros.

## Reglas de oro

1. **Nunca se trabaja directamente en `main`.** `main` siempre funciona.
2. **Una tarea = una rama = un Pull Request (PR).** Ramas pequeñas: mejor 3 PR de 200 líneas que 1 de 2.000.
3. **Todo PR lo revisa el otro** antes de hacer merge. En `risk/`, `execution/` y `core/` es obligatorio.
4. **Los tests en verde** (el check de GitHub sale en verde) antes de hacer merge.
5. **Al acabar la sesión, `/cierre`:** bitácora + `docs/ESTADO.md` (ver `docs/equipo/PROTOCOLO.md`).
6. **Nunca subáis claves, contraseñas ni datos de la cuenta del broker.** Van en `.env` (ignorado por git) o en el llavero del sistema.

## Nombres de ramas

| Tipo | Ejemplo |
| --- | --- |
| Funcionalidad nueva | `feat/risk-drawdown`, `feat/estrategia-tendencia` |
| Arreglo | `fix/data-huecos-fines-semana` |
| Documentación | `docs/actualizar-reparto` |

## El ciclo de una tarea

```powershell
# 1. Ponerse al día
git checkout main
git pull

# 2. Crear la rama de la tarea
git checkout -b feat/risk-drawdown

# 3. Trabajar (o pedirle a Claude Code que lo haga) y comprobar
python -m pytest
python -m ruff check .
python -m mypy

# 4. Guardar y subir
git add .
git commit -m "risk: límite de drawdown diario y total"
git push -u origin feat/risk-drawdown

# 5. Abrir el Pull Request en GitHub (botón "Compare & pull request") y avisar al otro
```

Con Claude Code basta con decirle: *"Haz la tarea X en una rama nueva, pasa los tests y abre un PR"*.

## Revisar un PR del otro

1. En GitHub → pestaña **Pull requests** → abrir el PR.
2. Pedidle a vuestro Claude `/revisar N` (o *"Revisa el PR #N siguiendo la checklist de CLAUDE.md"*).
3. Comentad lo que haga falta. Si está bien: **Approve** → **Merge** → **Delete branch**.

## Si los dos tocáis lo mismo (conflicto)

No pasa nada. Decidle a Claude: *"Actualiza mi rama con main y resuelve los conflictos explicándome cada uno"*.
Si el conflicto es en `core/contracts.py`, hablad antes entre vosotros.

## Ritmo de equipo

- **Al empezar cada sesión:** `/inicio` (pull, estado, bitácora, buzón y PR pendientes).
- **Al terminar:** `/cierre` (bitácora, estado, push y PR con traspaso).
- **Para pedir algo al otro:** `/mensaje` (Issue en su buzón), nunca solo por WhatsApp: así su Claude también se entera.
- **Una vez por semana (15–20 min):** repasar lo hecho, elegir tareas de la semana y apuntar decisiones en `docs/DECISIONES.md`.
- **Al cerrar una fase:** comprobar juntos la "condición de paso" de `docs/ARQUITECTURA.md` antes de seguir.
