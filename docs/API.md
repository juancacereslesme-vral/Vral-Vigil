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

## `/v1/calibrate`

Campos del formulario (multipart):

| Campo | Default | Rango | Qué hace |
|---|---|---|---|
| `file` | — | CSV ≤ 10 MB | Una fila por tick, una columna por feature, solo operación normal |
| `domain` | `MiDominio` | `[A-Za-z0-9_]{1,64}` | Nombre del dominio |
| `decay` | `0.99` | `[0.5, 1.0)` | Factor de olvido del CUSUM |
| `cal_frac` / `held_frac` | `0.60` / `0.25` | suma < 1 | Partición cal / held-out / test |
| `robust` | `false` | bool | MCD en vez de OAS |
| `arl0` | `1e5` | `[100, 1e6]` | ARL0 objetivo: ticks medios entre falsas alarmas en control |
| `k_sigma` | `0.5` | `[0, 5]` | `k = media + k_sigma·desvío` del score en control (held-out) |
| `tick_period` | — | `(0, 86400]` s | Solo informativo: horas medias entre falsas alarmas |

`h` es el menor umbral cuyo ARL0 simulado alcanza el objetivo bajo dos modelos
del score en control (block bootstrap del held-out y T² de Hotelling con error de
estimación); se toma el mayor de los dos. El detalle queda en
`diagnostics.cusum` (`arl0_estimate`, `h_by_model`, `arl0_rel_error`,
`arl1_design_shift`). La CLI equivalente es
`calibrate.py datos.csv --arl0 1e5 --k-sigma 0.5 --tick-period 0.085`.
