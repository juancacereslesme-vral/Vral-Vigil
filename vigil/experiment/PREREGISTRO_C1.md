# PREREGISTRO VIGIL C1 — Detección de desgaste de rodamiento
> Congelado antes de correr el experimento. NO modificar con resultados a posteriori.

## Hipótesis

Un motor de decisión Mahalanobis+CUSUM calibrado en baseline sano detecta desgaste
de rodamiento simulado (drift correlacionado en vibración→corriente→temperatura)
antes de que ningún feature individual supere su umbral de 3σ, manteniendo FPR < 1%
en operación sana.

## Setup

- Features: [vibración RMS (g), corriente RMS (A), temperatura (°C)]
- Baseline sano: Gaussiana multivariada (ver sim_motor.py: MEAN, SIGMA)
- Calibración: N_CAL = 300 ticks de motor sano
- Held-out sano: N_HELD = 300 ticks para calibrar h
- Test sano (FPR): N_HEALTHY = 7200 ticks (1 hora a 0.5 Hz)
- Test degradado (TPR): N_DEGRAD = 500 ticks por condición
- Seeds: 42, 7, 99

## Condiciones de degradación

| cond | drift_rate (g/tick) | σ_vib cruzado en tick | descripción |
|------|---------------------|-----------------------|-------------|
| C1a  | 0.002               | ~25 ticks             | lento       |
| C1b  | 0.010               | ~5 ticks              | moderado    |
| C1c  | 0.050               | ~1 tick               | rápido      |

Cada condición incluye corriente y temperatura correlacionadas con lag (ver sim_motor.py).

## CUSUM

- k  = μ_score_sano / 2     (referencia: media del score en held-out / 2)
- h  = percentil 99.9% del CUSUM en held-out (FA objetivo ≈ 0.1% por 1h)
- decay = 0.99               (leaky CUSUM, igual que daemon_perfd.jl)
- S(0) = 0

S(t) = max(0, decay * S(t-1) + score(t) - k)
ALERTA cuando S(t) > h

## Criterios de éxito (GATE)

| criterio | umbral | tipo |
|----------|--------|------|
| TPR C1b + C1c | = 1.0 en ≥ 2/3 seeds | obligatorio |
| FPR en N_HEALTHY = 7200 ticks | < 1% (< 72 alertas) | obligatorio |
| Latencia detección C1b | < 100 ticks desde inicio drift | obligatorio |
| TPR C1a (drift lento) | cualquier valor | informativo |

ÉXITO: todos los criterios obligatorios en ≥ 2/3 seeds.
FRACASO: FPR domina o TPR C1b/C1c < 1.0 en mayoría de seeds.

## Lo que NO se ajusta a posteriori

- MEAN y SIGMA del generador
- k, h, decay
- N_CAL, N_HELD, N_HEALTHY, N_DEGRAD
- Los drift_rates de C1a/C1b/C1c
- Las semillas

Cualquier cambio post-resultado se documenta como RETRACTACIÓN.
