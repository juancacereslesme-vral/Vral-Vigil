# Changelog

## Unreleased

- Benchmark LTO real (`vigil/tests/bench_cwru_lto.c`, `handwritten_cwru.c`):
  verifica empíricamente el claim del paper "static linking with LTO
  recovers the hand-written baseline" — antes no tenía ningún test que lo
  respaldara. Confirmado: `.so` dinámica 1.17-1.58x más lenta que C a mano,
  LTO estático 0.65-1.00x (empata o gana por ruido), en 7 corridas
  independientes. `paper.tex` actualizado con el resultado medido (PDF aún
  sin recompilar, no hay LaTeX disponible en este entorno).
- Soak test del runtime compilado (`vralc/tests/soak_test.c`,
  `docs/SOAK.md`): 10^8 ticks contra el `.so` de VIGIL CWRU 3D, canarios
  de estado, 6 variantes adversariales (NaN/Inf de 1 y 3 canales,
  denormal, salto ×1000), jitter de latencia por bloques.
- `examples/untested/`: separa los specs `.vral` no calibrados
  (aircraft_vibration, f1_powertrain, rocket_engine, wind_turbine) de los
  validados (motor_health, server_health, server_temp) en la raíz de
  `examples/`.
- `PENDIENTES.md`: memoria compartida entre sesiones de qué falta en el
  repo (suite de robustez del compilador, ítems JOSS).

## v0.3.0 — 2026-07
- Código completo del compilador (`vralc/`), la API (`api/`), y el
  vertical VIGIL (`vigil/`) — antes este repo solo tenía documentación.
- Licencia: Elastic License 2.0 → AGPL-3.0 + licencia comercial opcional.
- Axiomas unificados (A1-A4) en toda la documentación.
- Verificación de axiomas contra el disassembly compilado
  (`vralc/tools/verify_axioms.py`), sin falso-verde si todos los targets
  dan SKIP.
- Rate limiting en `/v1/ir`, `/v1/c`, `/v1/test`.
- Caps de defensa en profundidad: tamaño de spec en el parser (64 KB),
  filas en `calibrate.py` (100.000).
- Checksums SHA-256 para los `.mat` de CWRU en `reproduce.py`.
- Test de IR branchless (`test_ir_branchless.py`).
- Benchmark medido contra C escrito a mano (1.30-1.57x overhead).
