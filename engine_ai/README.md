# `engine_ai/`

**Dueño:** Sebastián (S21, Etapa 2c de `docs/TAREAS.md`) · **Revisor:** Carlos

Laboratorio con Claude por API: revisa el diario, propone variantes de parámetros y explica decisiones. **Nunca
opera**: sus propuestas se guardan como `pendiente_validacion` y solo entran si pasan `validation/`.

| Archivo | Qué hace |
| --- | --- |
| `client.py` | `ClaudeClient` (interfaz), `AnthropicClient` (SDK oficial, extra `[ai]`), límite de gasto mensual |
| `lab.py` | `python -m engine_ai.lab --revisar` / `--explicar N` |

Configuración: `config/engine_ai.example.yaml`. Clave: `ANTHROPIC_API_KEY` en `.env`. Si Claude falla o se acaba el
presupuesto, avisa y el motor sigue igual. Pruebas: `python -m pytest tests/test_engine_ai_lab.py`.
