# Changelog

## Unreleased

- **Historial reescrito el 29-11-2026** para limpiar los mensajes de
  commit. El contenido y las fechas no cambian, pero sí los identificadores.
  - **Commits citados como prueba:** los resultados de IMS, v2 y v3 dan el
    identificador nuevo y el original.
  - **Los originales siguen en GitHub,** en las referencias de cada PR.
- **Prueba preregistrada v3 en Paderborn** (`vigil/experiment/PREREGISTRO_RTF_V3.md`,
  `resultados_rtf_v3.md` y `rtf_v3.py`). Son 14 rodamientos llevados hasta
  el fallo, con carga y velocidad variables, y unos 152 GB que se descargan
  con comprobación de MD5.
  - **La regla:** "2× la línea base durante 1 min, despeje < 1.5× durante
    10 min".
  - **Resultado:** detecta 11 de 13 fallos, con falsas alarmas en 2 de 13
    ensayos. Cumple los dos criterios por un margen de un ensayo: contando
    B04, cuyo archivo de velocidad está mal escalado, el de falsas alarmas
    falla.
  - **Bandas de velocidad:** no cambian nada en este banco.
  - **Desviaciones:** tres, documentadas antes de calcular resultados:
    transporte de descarga, nombre de la columna de tiempo y velocidad de
    B04.
  - **Análisis posterior:** las dos falsas alarmas parecen degradaciones
    tempranas.
- **Reglas de alarma probadas fuera del host x86-64 con LLVM**
  (`vralc/tests/test_alarm_targets.py`, en CI):
  - **Cortex-M4F y Cortex-M3 en QEMU:** el `.o` de vralc reproduce bit a bit
    los veredictos y el estado de la referencia en 3000 capturas, tanto en
    coma flotante por hardware como por software.
  - **Backend C:** coincide bit a bit con la referencia en las cuatro
    especificaciones de alarma, y con el backend LLVM en un dominio con NaN.
- **Backend C (`cgen.py`) corregido.** Nunca se había compilado frente a una
  referencia, y tenía cuatro errores:
  - **El estado iba en un puntero por campo,** mientras que el `.h` generado
    declara un único `float* state`, así que un dominio con estado no
    compilaba con su cabecera. Ahora usa la misma ABI que el backend LLVM.
  - **`anynonfinite(c.payload)`** aplicaba `isfinite` al puntero, no a cada
    elemento.
  - **Los literales salían con 8 cifras significativas.** Ahora salen con 9,
    las necesarias para que un float32 vuelva exacto.
  - **`max`/`min` con NaN** no seguían la semántica del backend LLVM (si un
    operando es NaN, el resultado es el otro). Ahora sí.

  El arnés que genera `/v1/test` (`test_gen.py`) pasa a la misma ABI.

## v0.5.0 — 2026-11-29

**En resumen:**
- **El detector propio deja de presentarse como validado.** Falló las
  pruebas preregistradas hasta el fallo (IMS, FEMTO, XJTU-SY).
- **VRAL se presenta como lo que sí ha demostrado:** un compilador que
  traduce la lógica de alarma del ingeniero a código determinista,
  verificado bit a bit frente a una referencia.
- **Nueva forma de escribir esa lógica sin programar:** una tabla de reglas
  en CSV y la calibración de la línea base desde datos sanos.

**Compatibilidad:**
- **Sin cambios incompatibles.** Los dominios existentes generan el mismo IR
  y la API no cambia de forma.
- **Todo lo nuevo es aditivo:**
  - el intrínseco `ind`;
  - el bloque `alarm` y la tabla de reglas, que también se aceptan en la API;
  - `vralc --data`, `--emit-core` y `--emit-alarm`;
  - `vralc/src/supervisor.py`.
- **Lectura de fuentes:** `vralc` lee las que no son UTF-8 como Windows-1252
  en lugar de fallar.
- **Afirmaciones:** el README, la landing, el whitepaper, `paper.md` y
  `vigil/paper/*.tex` ya no presentan CWRU como validación.
  `vigil/paper/vral_report.tex` queda como informe histórico, con una nota.
  Los PDF de `vigil/paper/` no se han regenerado.

- **Calibración de la línea base desde un CSV sano (`vralc --data`).**
  - **Qué hace:** con la tabla de reglas o el bloque `alarm` y un CSV de la
    máquina sana, una sola orden calibra la línea base de cada señal y banda
    y compila.
  - **Qué escribe:** `<salida>_baseline.h` (con una macro que pasa todos los
    parámetros en el orden del ABI), `<salida>_baseline.json` y un informe.
  - **Si falta una banda:** si alguna no tiene 30 capturas sanas, no compila
    nada.
  - **Formato:** las columnas se buscan por nombre, el original o el
    identificador.
  - **Ejemplo:** `examples/datos_sanos_rodamiento.csv`, con datos sintéticos.
  - **Dependencias:** `alarm.calibrate_baselines` ya no necesita numpy.
- **Textos públicos corregidos.** README, landing, whitepaper, `paper.md` y
  `examples/README.md` ya no presentan CWRU como validación del detector.
  - **Qué es CWRU:** una prueba de humo con fallos provocados.
  - **Qué pasó con datos hasta el fallo:** el detector propio falló las
    pruebas preregistradas.
  - **Qué garantiza VRAL:** que el código compilado hace exactamente lo que
    dice la regla. No garantiza que la regla detecte bien.
- **Tabla de reglas (prototipo, `vralc/src/rules_table.py`).**
  - **Qué es:** un CSV con una fila por punto de medida (alerta, peligro,
    despeje y sus duraciones) que `vralc` reconoce por su contenido y compila
    sin escribir código. `--emit-alarm` muestra el bloque generado.
  - **Formato:** admite el separador `;`, la coma decimal y el BOM de Excel,
    y nombres de señal con espacios o tildes.
  - **Semántica:** la tabla se traduce a reglas `point` del bloque `alarm`,
    con umbrales, tiempos, validez y enclavamiento propios de cada señal.
  - **Comprobación:** la comparación bit a bit con el binario y
    `verify_axioms.py` incluyen `examples/reglas_rodamiento.csv`.
- **Bloque `alarm` (prototipo, `vralc/src/alarm.py`, `docs/ALARM.md`).**
  - **Qué hace:** escribe reglas de alarma de umbral como
    `alert when any > 2 x baseline for 5 min`, con despeje e histéresis,
    nivel de peligro, capturas inválidas y línea base por banda de velocidad
    (`speed`, `bands`).
  - **Cómo se compila:** se traduce a un dominio del núcleo (`vralc --emit-core`
    lo muestra), así que el verificador y los axiomas son los de siempre.
  - **Núcleo:** un intrínseco nuevo, `ind(condición)`, que da 0.0/1.0 sin saltos.
  - **Comprobación:** la semántica de referencia (`alarm.Reference`) se compara
    bit a bit con el `.so` compilado en 20 000 capturas (CI).
    `verify_axioms.py` incluye `examples/alarm_rodamiento.vral`.
  - **Calibración:** `alarm.calibrate_baselines` calcula la línea base por
    banda.
- **Supervisión del detector** (`vralc/src/supervisor.py`):
  - referencia por tramo y recalibración tras huecos (paradas);
  - alarma enclavada que cuenta episodios, no ticks;
  - objetivo de falsas alarmas en tiempo;
  - referencia que sigue la deriva lenta (opcional);
  - rechazo del modo común entre activos de un mismo eje.

  El kernel no cambia. Tests en `test_supervisor.py`.
- **Método corregido probado en FEMTO y XJTU-SY: FRACASO preregistrado.**
  El protocolo (`PREREGISTRO_RTF_V2.md`) se publicó antes de descargar los
  datos. En los 23 ensayos evaluables:

  | Método | Detecta | Ensayos con falsa alarma |
  |---|---|---|
  | Mahalanobis + CUSUM supervisado | 35 % | 83 % |
  | Banda media + 3σ sobre RMS | 70 % | 61 % |

  Según la regla fijada, se dejan de hacer afirmaciones sobre el detector
  propio de VRAL.

  Exploratorio: la banda escrita en VRAL (`vigil/band_4d.vral`) reproduce
  exactamente la de Python en los 32 ensayos.

  `vigil/experiment/resultados_rtf_v2.md`; README y landing actualizados.
- **Análisis posterior de por qué falla** (`vigil/experiment/analisis_fallos_v2.md`,
  `analisis_fallos_v2.py`). Es exploratorio, no confirmatorio.
  - **Causa:** el umbral se mide en σ de una referencia de minutos, y el
    nivel sano se desplaza ~2σ (9–18 % del RMS) durante el rodaje.
  - **Agravantes:**
    - la distancia es bilateral, así que también alarman las bajadas;
    - la curtosis;
    - la alarma no se cierra;
    - la recalibración tras paradas oculta fallos en IMS.
  - **Mejor variante:** alarmar cuando el RMS duplica su línea base
    detecta 21 de 23 fallos, con falsas alarmas en 6 de 23 ensayos. Ya
    compila con `band_4d.vral`. Queda pendiente de una prueba preregistrada
    con datos nuevos (v3).
  - **Campana de Gauss entre corridas** (ajustada con los otros
    rodamientos): 17 de 23 fallos detectados, falsas alarmas en 8 de 23.
    Mejora a v2, pero no a la regla de 2×, porque la variación sana tiene
    colas pesadas (2–3 % de las capturas sanas sobre μ + 3σ, frente al
    0.13 % de una gaussiana).
- **Validación preregistrada en NASA IMS (degradación hasta el fallo).** El
  protocolo (`vigil/experiment/PREREGISTRO_IMS.md`) se publicó antes de
  descargar los datos.
  - **Resultado: FRACASO del criterio de falsas alarmas.** Con 24 h de
    referencia y una falsa alarma cada 30 días como objetivo: 6094 alarmas
    tick a tick en rodamientos sanos frente a ~7 esperadas. Media + 3σ y T²
    de Hotelling fallan igual o peor.
  - **Detección.** Avisa 72 h antes en el único fallo limpio (ensayo 2). Las
    "detecciones" del ensayo 1 se deben a una parada de 6 días de la
    grabación tras la que todos los rodamientos cambian de nivel.
  - **Exploratorio, posterior:** contando episodios, 14 en sanos (~1 cada 15
    días por rodamiento); restando el modo común del eje, una detección
    plausible 54 h antes en el ensayo 3.

  `vigil/experiment/resultados_ims.md`, `ims_validation.py`,
  `ims_exploratory.py`. README y landing lo recogen como limitación.
- **Demo Cortex-M4F en QEMU con datos reales** (`examples/firmware/qemu_cortex_m4/`).
  - Variables (RMS, log-curtosis) calculadas en el MCU.
  - El kernel de VRAL compilado para `thumbv7em-none-eabihf` (192 bytes, 41
    instrucciones, sin saltos) reproduce los 840 veredictos de la `.so` de
    Linux en el ensayo 2 de IMS.

## v0.4.0 — 2026-11-29

**Compatibilidad:**
- **`/v1/calibrate` sin `tick_period`:** sigue igual (ARL0 = 1e5 ticks).
- **`/v1/calibrate` con `tick_period` y sin `arl0`:** el objetivo pasa a ser
  una falsa alarma por semana, y no 1e5 ticks.
- **`--arl0` en la CLI:** el máximo es 1e6 (antes 1e7).
- **Resultados CWRU publicados:** cambian, porque ahora salen del calibrador
  actual.

- **Resultados CWRU repetidos con el calibrador nuevo.** `vigil/reproduce.py`
  tenía su propia regla de umbral (k = media/2, h = p99.9 del held-out),
  con un ARL0 real de ~60 ticks. Ahora usa el calibrador de `vralc`:
  ARL0 = 10⁶ ticks, una falsa alarma cada ~24 h con ticks de 85 ms. Con
  los kernels compilados:
  - 2D y 3D sin falsas alarmas en los 58 ticks normales de prueba (antes,
    el 2D daba 1/58);
  - alarma en la primera ventana para los cuatro fallos (antes, Ball 0.007″
    en el tick 2 en 3D).

  Nuevo `vigil/experiment/resultados_reproduce.txt`; los resultados de
  julio quedan como históricos (`vigil/experiment/README.md`). El
  experimento de velocidades cruzadas no se ha repetido. `reproduce.py`
  acepta `--lib-3d`/`--lib-2d` (librerías ya compiladas) y `--out`; ya no
  mide latencia por ctypes, que medía la llamada desde Python y no el
  kernel.
- **Checksum de `ir021_1797.mat`.** El `109.mat` que sirve hoy CWRU no
  coincide con el SHA-256 registrado en julio (238 ventanas frente a 119);
  su contenido es el registro esperado. `vigil/checksums.txt` actualizado.
- **Afirmaciones corregidas en la web, el README, `paper.md`,
  `whitepaper.md` y `paper.tex`:**
  - `coherence` no es un "axioma verificado en compilación para todo
    payload", sino una comprobación entre payloads consecutivos que se
    ejecuta en cada tick;
  - el rendimiento ya no dice "1.30–1.57×" ni "LTO sin medir": ahora remite
    a `docs/BENCHMARK.md`;
  - los resultados CWRU, el método de calibración y los porcentajes de
    reparto (eran 120/60/58 ticks, no 60/25/15 %) están actualizados;
  - CWRU se presenta como banco de laboratorio, no como "datos
    industriales reales";
  - `server_health`/`server_temp` pasan de "validados" a plantillas, porque
    no hay evaluación publicada;
  - el informe técnico de la web, antes "Coming soon", enlaza a
    `whitepaper.md`.

  El PDF de `paper.tex` sigue sin recompilar.
- **Calibración: objetivo de falsas alarmas en tiempo.** El ARL0 se fijaba
  en ticks (1e5 por defecto), y con los ticks de 85 ms de CWRU eso es una
  falsa alarma cada ~2,4 h por máquina: unas 10 al día. Ahora, con
  `--tick-period` (API: `tick_period`), el objetivo se expresa en tiempo:
  `--false-alarm-every 30d` (API: `false_alarm_hours`), y por defecto una
  por semana. Sin `tick_period` sigue siendo 1e5 ticks. El máximo es 1e6
  ticks en CLI y API, porque más allá la simulación ya no fija `h` con
  fiabilidad (la CLI aceptaba hasta 1e7). Un objetivo por defecto no
  alcanzable se recorta a 1e6 con un aviso (`arl0_note`); uno explícito se
  rechaza explicando cómo conseguirlo (ticks más largos). Nuevos
  diagnósticos: `arl0_source`, `arl0_note`, `false_alarms_per_day`.
- **Windows.** `compiler.py` importaba `resource` (solo POSIX) y fallaba al
  arrancar. Ahora los rlimits y el kill por grupo de procesos son solo
  POSIX; en Windows el timeout de clang mata el proceso con `kill()`. Allí
  funcionan `--emit-ir` y los `.o` bare-metal (`--target thumbv7em-none-eabihf`,
  etc.); pedir una `.so` de Linux da un mensaje claro en vez de un error.
  Los `.vral`, `.ll`, `.h` y CSV se leen y escriben en UTF-8 (los CSV
  aceptan BOM de Excel). Nuevo job `windows` en CI (tests sin
  integración, IR, `.o` de Cortex-M y el paquete pip).
- **Paquete pip.** `pyproject.toml`: `pip install
  git+https://github.com/juancacereslesme-vral/Vral-Vigil` instala los
  comandos `vralc` y `vralc-calibrate` (extra `[calibrate]` para numpy y
  scipy). CI lo instala en un venv limpio y compila un ejemplo.

## v0.3.0 — 2026-11-29

**Compatibilidad de la API:** `/v1/calibrate` acepta `arl0`, `k_sigma` y
`tick_period`, y su respuesta trae `diagnostics.cusum` en lugar de
`h_ci_95`. `/v1/compile` y `/v1/ir` aceptan `fp_contract` (default `false`).
Con los valores por defecto, el código generado mantiene la aritmética
IEEE estricta de v0.2.0.

- **Landing: la CSP bloqueaba Chart.js y Monaco.** La política solo permitía
  scripts de `'self'`, así que el navegador rechazaba los dos scripts de
  jsdelivr y la página quedaba sin gráficos ni editor. Ahora `script-src`,
  `style-src` y `font-src` admiten solo las rutas `chart.js@4.4.3/` y
  `monaco-editor@0.47.0/` (no todo el CDN), y `worker-src` admite `blob:`
  para los workers de Monaco. También: `/health` como alias de `/v1/health`
  (antes 404), e `index.html`/`model.json` se leen como UTF-8 (fallaban en
  Windows). Tests en `api/tests/test_main.py`.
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

- **Benchmark VRAL vs C vs Rust con el mismo LLVM**
  (`vigil/tests/bench_xlang/`, `docs/BENCHMARK.md`). Un harness en C llama
  al C escrito a mano, a VRAL (con y sin `--fp-contract`) y a Rust (con y sin
  `mul_add`) como `.so`, en estático y con ThinLTO entre lenguajes, y antes de
  medir comprueba que todos dan los mismos veredictos que el C. En un Xeon
  8280 con LLVM 23, la diferencia entre C, Rust y VRAL se explicaba por la FMA
  y por las sumas `+0.0` del IR anterior, no por LLVM. Workflow `bench-xlang`:
  lo compila y lo corre en cada PR que toca el compilador (prueba de humo, no
  medición).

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
## v0.2.0 — 2026-07-05

(Esta sección figuraba como "v0.3.0" por error; el tag, `api/main.py` y
`CITATION.cff` de esta versión dicen 0.2.0.)

- Soak test del runtime compilado (`vralc/tests/soak_test.c`,
  `docs/SOAK.md`): 10^8 ticks contra el `.so` de VIGIL CWRU 3D, canarios
  de estado, 6 variantes adversariales (NaN/Inf de 1 y 3 canales,
  denormal, salto ×1000), jitter de latencia por bloques.
- `examples/untested/`: separa los specs `.vral` no calibrados
  (aircraft_vibration, f1_powertrain, rocket_engine, wind_turbine) de los
  validados (motor_health, server_health, server_temp) en la raíz de
  `examples/`.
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
- Benchmark medido contra C escrito a mano (1.30-1.57x overhead; superado
  en v0.3.0, ver `docs/BENCHMARK.md`).
