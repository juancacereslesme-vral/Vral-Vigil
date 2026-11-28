# API reference (CaaS)

| Endpoint | Método | Qué hace |
|---|---|---|
| `/v1/compile` | POST | `.vral` → `.zip` (binario + header + build.log) |
| `/v1/ir` | POST | `.vral` → LLVM IR |
| `/v1/c` | POST | `.vral` → C99 portable |
| `/v1/test` | POST | `.vral` → harness de test C |
| `/v1/calibrate` | POST | CSV → `model.json` calibrado |
| `/v1/health` | GET | healthcheck |

Rate limit: 20 req/min por IP.

`/v1/compile` y `/v1/ir` aceptan el form field opcional `fp_contract`
(bool, default `false`). Con `true`, el IR permite fusionar `a*b+c` en FMA.
Es más rápido en CPUs con FMA, pero los resultados dejan de ser bit a bit
iguales entre targets (ver [AXIOMS.md](AXIOMS.md#reproducibilidad-numérica-entre-targets-y---fp-contract)).
