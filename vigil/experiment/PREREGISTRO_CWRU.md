# PREREGISTRO VIGIL C1-real — Benchmark CWRU
> Congelado antes de correr el experimento. NO modificar con resultados a posteriori.

## Dataset

Case Western Reserve University Bearing Data Center
- Velocidad: 1797 RPM (carga máxima de prueba)
- Muestreo: 12 kHz
- Archivos: `normal.npz`, `ir_7.npz`, `ir_21.npz`, `or_7.npz`, `ball_7.npz`

## Features

- `RMS_DE` (g): raíz media cuadrática del canal drive-end por ventana
- `RMS_FE` (g): raíz media cuadrática del canal fan-end por ventana
- Ventana: 1024 muestras ≈ 85 ms por tick a 12 kHz

## Splits (datos sanos, N=238 ticks totales)

| split      | ticks    | uso                             |
|------------|----------|---------------------------------|
| Cal        | 0..119   | ajustar mean + inv_cov           |
| Held-out   | 120..179 | calibrar k y h de CUSUM          |
| FPR test   | 180..237 | contar falsas alarmas (FPR)      |

## CUSUM (idéntico a C1 sintético)

- decay = 0.99
- k     = μ_score_sano / 2    (media del score en held-out)
- h     = percentil 99.9 del CUSUM en held-out
- S(0) = 0
- S(t) = max(0, decay·S(t-1) + score(t) − k)
- ALERTA cuando S(t) > h; reset tras alarma

## Condiciones de fallo (datos de rodamiento defectuoso)

| archivo   | tipo  | diámetro (pulgadas) | descripción                        |
|-----------|-------|---------------------|------------------------------------|
| ir_7.npz  | IR    | 0.007"              | defecto en pista interior pequeño  |
| ir_21.npz | IR    | 0.021"              | defecto en pista interior grande   |
| or_7.npz  | OR    | 0.007"              | defecto en pista exterior pequeño  |
| ball_7.npz| Ball  | 0.007"              | defecto en elemento rodante        |

Para cada condición: todos los ticks disponibles (~118 ticks) presentados al
sistema calibrado en sano. Se mide: primera alarma CUSUM y score medio.

## Criterios de éxito (GATE)

| criterio                                       | umbral       | tipo          |
|------------------------------------------------|--------------|---------------|
| FPR en FPR-test (58 ticks sanos)               | < 5%         | obligatorio   |
| Primera alarma CUSUM en IR_7 dentro de N ticks | ≤ 30 ticks   | obligatorio   |
| Primera alarma CUSUM en IR_21                  | ≤ 20 ticks   | obligatorio   |
| Primera alarma CUSUM en OR_7                   | ≤ 30 ticks   | obligatorio   |
| Primera alarma CUSUM en Ball_7                 | cualquiera   | informativo   |

ÉXITO: los tres criterios obligatorios cumplen.
FRACASO: FPR > 5% O algún fallo IR/OR no alarma dentro del umbral.

## Lo que NO se ajusta a posteriori

- Ventana (1024 muestras)
- Splits (0:120, 120:180, 180:238)
- decay, k, h (calculados de los datos, no elegidos a mano)
- Los umbrales de gate
- Los archivos usados

Cualquier cambio post-resultado se documenta como RETRACTACIÓN.
