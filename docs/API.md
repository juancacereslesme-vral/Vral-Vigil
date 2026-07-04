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
