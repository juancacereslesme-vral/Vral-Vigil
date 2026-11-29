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
- **Vecindad (`nb_*`): lecturas fuera del buffer.** Las primitivas cargaban
  `neighbors[i]` para todo `i < max` y descartaban el valor con `select`
  después: con `nb_n < max` leían memoria ajena (con `nb_n <= 0`, ya en
  `i = 0`; reproducido con una página de guardia: violación de acceso).
  Además `nb_vote` recorría siempre 8 vecinos ignorando `neighborhood ... max`,
  y con `nb_n > max`, `nb_count`/`nb_mean` usaban `nb_n` aunque solo se
  sumaban `max` vecinos. Ahora todas usan `n_eff = clamp(nb_n, 0, max)` y el
  puntero de cada vecino se elige con `select` entre `&neighbors[i]` y un
  vecino de relleno (global constante) con el neutro de la operación. Test con
  página de guardia (`vralc/tests/test_nb_bounds.py`, clang o llvmlite).
- **A3 en x86-64 con vecindad.** Los dominios con `nb_*` tenían 20-21 saltos
  condicionales en `transition` a -O3: x86 no tiene cmov para registros SSE y
  un `select` de float con condición entera se expande a saltos. Ahora ningún
  `select` de float depende de un `icmp` (vecinos de relleno con el neutro,
  `uitofp` para el voto, división por `max(n_eff, 1)`): 0 saltos en x86-64,
  aarch64 y Cortex-M4F.
- **A2: sin libm.** `max`/`min` (`llvm.maxnum`/`minnum`) se compilaban a
  llamadas a `fmaxf`/`fminf` en ARMv7 (Cortex-M4F, ARM32 Linux) y en targets
  sin FPU, y `sqrt` a `sqrtf` sin FPU: símbolos de libm sin resolver en el
  objeto, también en el dominio del motor. Ahora, fuera de x86-64/aarch64,
  `max`/`min` se emiten con `fcmp` + `select` (misma semántica con NaN) y, en
  targets sin FPU (Cortex-M3/M0+, RV32IMC), `sqrt` por software (Newton con
  iteraciones fijas, subnormales escalados; ≤ 1 ulp medido en float32).
  Tests: `test_float_portable.py`.
- **`.o` bare-metal sin la ABI del header.** `compile_vral` forzaba
  `emit_lib=False` en targets bare-metal: el `.o` que entrega `/v1/compile`
  traía el `main` de prueba (`printf` → `puts` sin resolver, y un `main` que
  choca con el del firmware) y **no** traía `<dominio>_transition`, la función
  que declara el `.h`. Ahora el IR es siempre el de librería y solo cambia el
  tipo de salida. Lo detectó el nuevo chequeo A2 en CI.
  Test: `test_baremetal_object.py` (clang).
- **`verify_axioms.py`:** A2 ahora lee los símbolos sin resolver del ELF
  (parser propio, sin `llvm-nm`): PASS sin externos, RUNTIME si solo hay
  rutinas de compiler-rt en softfloat, FAIL con cualquier otra (libc/libm).
  Antes solo buscaba instrucciones de syscall. Verifica además un dominio con
  vecindad, compila el IR de librería a objeto con `clang -c` (antes, un
  ejecutable con `printf`; arm64 quedaba en SKIP por falta de enlazador
  cruzado), revisa todas las funciones `*transition*` y el
  patrón de x86 ya no cuenta `jmp` como salto condicional. Tests:
  `test_verify_axioms_a2.py` (corren sin clang, con llvmlite).
  Mediciones con llvmlite/LLVM 22; CI las repite con el clang de Ubuntu.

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
