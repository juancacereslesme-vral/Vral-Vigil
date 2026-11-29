# Changelog

## Unreleased

- **El `.o`/`.so` solo exporta la ABI del header.** Con un solo dominio,
  las funciones auxiliares (`transition`, `coherence`, `mahalanobis`,
  `dot`, `norm`, `distancia`, `rms`, `kurtosis`) tenían linkage externo;
  solo eran internas en multi-dominio. Enlazar con un firmware que ya
  definía uno de esos nombres, o dos dominios compilados por separado,
  fallaba con `duplicate symbol: transition` (reproducido con `clang -shared`).
  Ahora son siempre `internal` y el objeto exporta solo
  `<dominio>_transition`/`<dominio>_coherence` (más el `main` de prueba sin
  `--emit-lib`). Test: `test_exported_symbols.py`. `verify_axioms.py` ahora
  verifica el objeto de librería (`clang -c` sobre el IR de `--emit-lib`) en
  vez del ejecutable de prueba, donde `@transition` interna se inlinea en
  `main` y el hot path ya no se podía aislar; su patrón de x86 deja de contar
  `jmp` como salto condicional.
- **codegen: tres defectos de rendimiento del IR** (`vralc/src/codegen.py`).
  - Reducciones sin semilla `+0.0`: `mahalanobis`, `dot`, `norm`,
    `distancia`, `rms`, `kurtosis`, `nb_vote` y `nb_mean` arrancan del
    primer término en vez de `fadd 0.0, x`; los `let` y los literales ya no
    se copian con `fadd x, 0.0`/`fadd 0.0, c`. Como `0.0 + x` no es `x`
    cuando `x = -0.0`, LLVM no podía borrarlas y quedaban 2
    `vaddss`/`vaddps` contra un registro en cero por tick en el dominio
    CWRU. Mismo orden de asociación; solo puede cambiar el signo de un
    resultado exactamente cero (los veredictos no cambian).
  - `--cpu <nombre>` / `--features <lista>` (opt-in, sin cambios por
    defecto): emiten `"target-cpu"`/`"target-features"` en cada `define`.
    Sin ellos, ThinLTO no inlinea `<dominio>_transition` en un caller C
    compilado con `-march=native` ("conflicting target features"): la
    función sin atributos hereda todas las features nominales del CPU que
    el linker recibe por `-mcpu`, y si el caller tiene alguna menos (típico
    en VMs) no es subconjunto. `--cpu native` copia exactamente lo que
    clang pone en C con `-march=native`. Valores validados contra un
    alfabeto cerrado (sin inyección de IR).
  - `--fp-contract` (CLI) / `fp_contract` (form field de `/v1/compile` y
    `/v1/ir`), default apagado: `contract` en `fadd`/`fsub`/`fmul` para
    permitir FMA. Con `-march=cascadelake` (clang 22) el kernel CWRU emite
    la misma secuencia de instrucciones aritméticas que el C escrito a mano
    con `-fno-math-errno` (no hace falta `nsz` una vez quitadas las
    semillas). Rompe la igualdad bit a bit entre targets con y sin FMA; ver
    `docs/AXIOMS.md`.
  - Medido (2026-11-28, Xeon Platinum 8280, clang 23.1.6, ns/tick, mediana
    de 11 rondas de 2·10^7 ticks): C `-fno-math-errno` ~5.65, VRAL de main
    ~7.1 (1.20-1.27x), IR de main parcheado a mano con `contract nsz` bajo
    LTO ~5.95 (1.05x).
- **Corrección: benchmark LTO sesgado.** La entrada anterior ("`.so`
  dinámica 1.17-1.58x, LTO estático 0.65-1.00x, empata o gana por ruido")
  queda retirada: `vigil/tests/handwritten_cwru.c` se compilaba sin
  `-fno-math-errno`, así que su `sqrtf` conservaba la rama de errno y la
  ruta a libm (y derramaba 4 registros xmm) mientras el IR de vralc usa
  `@llvm.sqrt.f32` sin errno. Con la referencia corregida LTO **no**
  recupera el baseline de C: VRAL es 1.20-1.27x más lento, y el modo de
  llamada (`.so`/estático/LTO) casi no influye porque el loop está acotado
  por la latencia de la recurrencia CUSUM. `bench_cwru_lto.c` (flags de
  build) y `paper.tex` corregidos (PDF aún sin recompilar).
- Benchmark LTO real (`vigil/tests/bench_cwru_lto.c`, `handwritten_cwru.c`):
  harness que compara `.so` dinámica, `.o` estático+LTO y C escrito a mano
  con payload variable por iteración. (Su resultado original está
  corregido arriba.)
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
