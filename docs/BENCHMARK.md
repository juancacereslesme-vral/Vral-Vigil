# Benchmark: VRAL vs C escrito a mano vs Rust

Compara el mismo detector (Mahalanobis 2D + CUSUM leaky, dominio CWRU) escrito
en tres lenguajes y compilado **con el mismo LLVM**, para separar lo que cuesta
el lenguaje de lo que cuesta el backend.

Código: [`vigil/tests/bench_xlang/`](../vigil/tests/bench_xlang/)

| Kernel | Fuente | Notas |
|---|---|---|
| C | `vigil/tests/handwritten_cwru.c` | `-O3 -march=native -fno-math-errno` (sin la rama de `errno` de `sqrtf`) |
| VRAL | `vigil/motor_health_cwru.vral` → `vralc --emit-lib --cpu native` | IEEE estricto: sin fusión de `a*b+c` |
| VRAL+contract | igual, con `--fp-contract` | permite FMA, como hace clang con el C |
| Rust | `rust_kernel.rs`, `rust_transition` | rustc nunca fusiona `a*b+c` por su cuenta |
| Rust+mul_add | `rust_kernel.rs`, `rust_fma_transition` | `mul_add` explícito |

## Método

- **Un solo harness en C** (`harness.c`) llama a los cuatro kernels por la misma
  ABI C, en tres modos:
  - `.so` cargada con `dlopen` (como la usa la API);
  - enlace estático sin LTO;
  - enlace estático con **ThinLTO entre lenguajes** (`clang -flto=thin` +
    `rustc -Clinker-plugin-lto` + `ld.lld`), donde el enlazador puede inlinear
    los cuatro.
- 20 millones de ticks × 11 rondas intercaladas por kernel; se reporta la
  mediana y el rango intercuartil. Proceso fijado a un núcleo con `taskset`.
- **Antes de medir**, cada kernel debe dar los mismos veredictos que el C y el
  mismo estado (tolerancia relativa 1e-3, por la FMA) en 10⁵ ticks.
- El estado CUSUM encadena un tick con el siguiente, como en uso real, así que
  el bucle está limitado por la **latencia** de esa recurrencia, no por el
  throughput.
- `run.sh` comprueba con `objdump` que tras LTO no queda ninguna llamada a los
  kernels.

## Cómo correrlo

Requiere Linux x86-64, `python3`, `rustc` y un clang + `ld.lld` cuya versión
mayor de LLVM sea **≥ la de rustc** (el LTO lee el bitcode de rustc):

```sh
rustc -vV | grep LLVM                       # p. ej. "LLVM version: 23.1.5"
wget https://apt.llvm.org/llvm.sh && sudo bash llvm.sh 23
CLANG=clang-23 LLD=ld.lld-23 vigil/tests/bench_xlang/run.sh
```

Variables opcionales: `REPS` (repeticiones, 3), `CPU` (núcleo para `taskset`,
1) y `REQUIRE_INLINE=1` (fallar si LTO deja alguna llamada a un kernel). El
workflow `bench-xlang` de CI lo ejecuta con `REPS=1 REQUIRE_INLINE=1` en cada
PR que toca el compilador o el benchmark. Es una prueba de que compila y corre, no una
medición: los runners compartidos dan números con ruido.

## Resultados

### Xeon dedicado, IR anterior

**Máquina:** DigitalOcean CPU-Optimized (CPU dedicada), Intel Xeon Platinum
8280, Ubuntu 24.04, clang 23.1.6, rustc 1.100.1 (LLVM 23.1.5), 28-11-2026.
Mediana de cada corrida, 3 corridas; el IQR dentro de cada corrida fue < 1 %.

> **Ojo:** se midió con el IR que generaba `vralc` *antes* de que existieran
> `--cpu` y `--fp-contract`. Ese IR traía dos sumas `+0.0` por tick y no
> declaraba `target-cpu`/`target-features`. La última fila es ese IR editado a
> mano con `contract nsz` y los atributos de CPU, que es lo que `vralc` emite
> ahora con `--cpu native --fp-contract` (ya sin las sumas `+0.0`, que no
> necesitan `nsz`). Las cifras con el compilador actual están en la sección
> siguiente, medidas en otra CPU; en el Xeon dedicado no se han repetido.

| Kernel | `.so` (dlopen) | Estático | LTO |
|---|---|---|---|
| C (`-fno-math-errno`) | 5.59–5.69 ns | 5.73–5.82 ns | 5.63–5.70 ns |
| VRAL (IR anterior) | 7.10–7.18 ns (1.26–1.27×) | 6.89–7.02 ns (1.20–1.21×) | 6.99–7.20 ns (1.24–1.26×) |
| Rust | 6.65–6.72 ns (1.18–1.19×) | 6.73–6.87 ns (1.17–1.18×) | 6.41–6.47 ns (1.12–1.14×) |
| Rust + `mul_add` | 5.77–5.85 ns (1.03×) | 5.70–5.77 ns (0.99–1.00×) | 5.65–5.73 ns (1.00–1.01×) |
| VRAL IR + `contract nsz` + atributos de CPU | — | — | 5.93–5.98 ns (1.05×) |

### Con el compilador actual (runner de CI)

Primera corrida con el `vralc` actual (sin sumas `+0.0`, `--cpu native`), en
el job `bench-xlang` de CI
([run 46208303191](https://github.com/juancacereslesme-vral/Vral-Vigil/actions/runs/46208303191)):
AMD EPYC 7763 en un runner **compartido**, clang 23.1.6, rustc 1.100.1 (LLVM
23), **una sola corrida**. El IQR dentro de la corrida fue < 0,5 %, pero en un
runner compartido eso no descarta ruido entre corridas. LTO inlineó los cuatro
kernels en ambas variantes (0 llamadas).

| Kernel | `.so` (dlopen) | Estático | LTO |
|---|---|---|---|
| C (`-fno-math-errno`) | 4.80 ns | 4.79 ns | 2.38 ns |
| VRAL | 5.44 ns (1.13×) | 5.39 ns (1.12×) | 2.89 ns (1.22×) |
| VRAL+contract | 4.79 ns (1.00×) | 4.79 ns (1.00×) | 2.59 ns (1.09×) |
| Rust | 5.44 ns (1.13×) | 5.38–5.39 ns (1.12–1.13×) | 2.90 ns (1.21–1.22×) |
| Rust + `mul_add` | 4.84–4.85 ns (1.01×) | 4.70–4.71 ns (0.98×) | 2.38–2.39 ns (1.00×) |

- **VRAL sin FMA ahora iguala a Rust sin FMA** en los tres modos: las sumas
  `+0.0` eran todo lo que los separaba.
- **VRAL con `--fp-contract` iguala al C** como `.so` y en estático. Inlineado
  por LTO queda a 1.09×; esa diferencia no se analizó.
- En esta CPU, inlinear sí importa: LTO reduce el tick de ~4.8 a ~2.4 ns,
  mientras que en el Xeon apenas cambiaba.

## Qué explica las diferencias

Visto en el ensamblador de las funciones fuera de línea:

- **C y Rust+`mul_add` generan exactamente las mismas instrucciones.** Rust no es
  más lento que C: la diferencia está en la FMA.
- **La FMA decide.** clang fusiona `decay*state + score` en un `vfmadd`
  (`-ffp-contract=on` por defecto). Esa operación está en la cadena que une un
  tick con el siguiente, así que fusionarla ahorra unos 4 ciclos (~1 ns) por
  tick. rustc nunca fusiona por su cuenta; VRAL solo con `--fp-contract`.
- **El IR anterior de VRAL** era igual al de Rust sin FMA más dos sumas `+0.0`
  por tick, que LLVM no puede borrar sin `nsz` (eliminadas desde
  `perf/ir-codegen`). Con `contract` y los atributos de CPU, el ensamblador de
  VRAL coincide con el del C salvo el orden de dos instrucciones finales.
- **El modo de llamada casi no importa en Linux x86-64:** la ABI SysV pasa los
  7 argumentos en registros y el bucle está limitado por latencia, así que la
  llamada se solapa con la espera. En un portátil Windows la llamada a la DLL
  costó unos 5 ns más; ahí cambian la CPU y la ABI, y no se analizó a fondo.
- **LTO solo inlinea VRAL si el IR declara la CPU.** Sin `target-cpu`/
  `target-features`, el inliner rechaza la transition dentro de código
  compilado con `-march=native` ("conflicting target features"). Ahora basta
  con `--cpu native`. En este kernel inlinear no cambió el tiempo, por la misma
  razón del punto anterior.

## Conclusiones y límites

- **LLVM no es el cuello de botella:** los tres lenguajes pasan por el mismo
  backend, y las diferencias vienen del IR que escribe cada front-end.
- **La FMA es una decisión, no un descuido.** `--fp-contract` cambia el
  redondeo frente a targets sin FMA (Cortex-M0+, RV32 soft-float) y frente a
  la calibración en Python, de la que depende el ARL0 prometido. Por eso viene
  desactivada por defecto (ver `docs/AXIOMS.md`).
- **En la práctica no importa:** ~6–7 ns por tick frente a ticks separados
  decenas de milisegundos.
- **Alcance limitado:** una máquina, un kernel 2D y solo x86-64. No se midió
  en ARM ni en Cortex-M.
