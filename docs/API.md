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
| `tick_period` | — | `(0, 86400]` s | Segundos por tick. Con él, el objetivo de falsas alarmas se fija en tiempo |
| `false_alarm_hours` | una por semana (con `tick_period`) | `(0, 87600]` h | Una falsa alarma cada N horas en operación normal; requiere `tick_period` |
| `arl0` | `1e5` (sin `tick_period`) | `[100, 1e6]` ticks | Alternativa en ticks: ARL0 objetivo. No se combina con `false_alarm_hours` |
| `k_sigma` | `0.5` | `[0, 5]` | `k = media + k_sigma·desvío` del score en control (held-out) |

`h` es el menor umbral cuyo ARL0 simulado alcanza el objetivo bajo dos modelos
del score en control (block bootstrap del held-out y T² de Hotelling con error de
estimación); se toma el mayor de los dos. El detalle queda en
`diagnostics.cusum` (`arl0_estimate`, `h_by_model`, `arl0_rel_error`,
`arl1_design_shift`, `arl0_source`, `false_alarms_per_day`). La CLI equivalente es
`calibrate.py datos.csv --tick-period 10 --false-alarm-every 30d`
(o `--arl0 1e5` en ticks).

El objetivo se resuelve así: `arl0` explícito; si no, `false_alarm_hours` /
`tick_period`; si no, con `tick_period`, una falsa alarma por semana; sin
`tick_period`, 1e5 ticks. El máximo calibrable es 1e6 ticks, porque más allá
la simulación ya no ve suficientes alarmas para fijar `h`. Con ticks cortos
(los 85 ms de CWRU, por ejemplo) una por semana no es alcanzable: el default
usa 1e6 ticks y lo avisa en `arl0_note`, y un `false_alarm_hours` explícito
fuera de rango se rechaza con 400. Para espaciar más las falsas alarmas hay
que decidir sobre ticks más largos.
