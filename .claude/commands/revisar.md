---
description: Revisar un PR del otro miembro del equipo
argument-hint: número del PR
---
Revisa el PR #$ARGUMENTS:

1. `gh pr view $ARGUMENTS` y `gh pr diff $ARGUMENTS`. Lee también su sección Traspaso y la última entrada de bitácora.
2. Aplica la checklist de revisión de `CLAUDE.md` (look-ahead, supervivencia, costes, caminos que se salten `risk/`,
   contratos, tests, tipado, secretos, ESTADO/BITÁCORA actualizados).
3. Si puedes, haz checkout de la rama y ejecuta los tests.
4. Deja la revisión en GitHub con `gh pr review $ARGUMENTS --comment --body "..."` (o `--approve` si todo está bien,
   o `--request-changes` si hay un problema de riesgo). Firma con tu nombre de Claude.
5. Resume al humano el veredicto en 3 líneas. No hagas merge sin que el humano lo pida.
