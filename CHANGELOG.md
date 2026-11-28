# Changelog

## Unreleased

- **Calibrador: `h` por ARL0 objetivo** (`vralc/src/calibrate.py`). La regla
  anterior (k = media/2, h = p99.9 de la trayectoria CUSUM del held-out) dejaba
  k por debajo de la media del score en control: deriva positiva, y ARL0 ≈
  longitud del held-out (64 ticks medidos en CWRU 3D, ~5,5 s a 85 ms/tick).
  Ahora k = μ0 + k_sigma·σ0 y h se busca por simulación Monte Carlo para un
  ARL0 objetivo (`--arl0`, default 1e5), bajo block bootstrap y T² de Hotelling,
  quedándose con el mayor. Sobre datos gaussianos nuevos, el ARL0 real queda en
  o por encima del objetivo (`vralc/tests/test_calibrate_arl.py`).
  **Cambio de salida:** se elimina `diagnostics.h_ci_95` (era un IC de un
  percentil de una trayectoria autocorrelacionada, demasiado estrecho) y se
  añade `diagnostics.cusum`. Nuevos parámetros en CLI y en `/v1/calibrate`:
  `arl0`, `k_sigma`, `tick_period`. Los experimentos de `vigil/experiment/`
  conservan su copia de la regla antigua y sus resultados publicados no se
  han recalculado.
- **Codegen: `kurtosis` con payload ≥ 21 generaba IR inválido** (`%kt_d2{i}`
  con i=0 colisionaba con `%kt_d{20}`). Nombres con separador
  (`%kt_d2_{i}`); test de unicidad SSA para todos los intrínsecos
  (`vralc/tests/test_ir_unique_ssa.py`).
- **API: errores de clang visibles.** `/v1/compile` y `/v1/ir` devolvían solo
  `"vralc: error en clang:"`, sin el stderr de clang. Ahora se devuelve desde la
  primera línea `vralc:` hasta el final (rutas de tmp saneadas, máx. 4000 chars).
- `calibrate.py` escribe `model.json` en UTF-8 explícito (fallaba en Windows).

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
