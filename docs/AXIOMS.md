# Axiomas y su verificación

| Axioma | Qué garantiza | Cómo se verifica |
|---|---|---|
| A1 | Sin allocación dinámica en el hot path | ausencia de símbolos malloc/free/calloc/realloc en el disassembly |
| A2 | Sin syscalls | ausencia de instrucciones syscall/svc/ecall |
| A3 | Branchless / O(1) — solo hard-float | ausencia de saltos condicionales en el hot path; softfloat reporta SOFTFLOAT, no PASS |
| A4 | Estado caller-owned | por diseño del ABI |

```bash
python3 vralc/tools/verify_axioms.py
```

## Reproducibilidad numérica entre targets y `--fp-contract`

Por defecto `vralc` emite `fadd`/`fsub`/`fmul` **sin** flags fast-math. Cada
operación redondea a `float` por separado, en el orden que fija el `.vral`,
así que el mismo dominio da resultados bit a bit iguales en x86-64,
aarch64, Cortex-M4F, Cortex-M0+ (soft-float) y RV32IMC. Eso es lo que
permite usar un replay grabado en un target como referencia para otro.

`--fp-contract` (CLI) / `fp_contract=true` (form field de `/v1/compile` y
`/v1/ir`) agrega `contract` a esas operaciones. LLVM puede entonces fusionar
`a*b + c` en una FMA, que redondea **una sola vez**. En el kernel CWRU, en
x86-64 con FMA, el resultado es el mismo código que clang genera para el C
escrito a mano (clang ya contrae el C por defecto). Lo medido en un Xeon
8280 bajo LTO es 1.05x del C, contra 1.20-1.27x sin contracción.

El costo es que el resultado pasa a depender del target:

| Target | ¿FMA? | Con `--fp-contract` (LLVM 22, kernel CWRU) |
|---|---|---|
| x86-64 baseline (sin `--cpu`) | no | sin cambio: no hay instrucción FMA |
| x86-64 con `--cpu haswell`/`native`, aarch64 | sí | `vfmadd*`/`fmadd`: redondeo de FMA |
| `thumbv7em-none-eabihf` (flags de vralc: CPU genérico + `fpv4-sp-d16`) | sí (VFMA) | `vfma`: redondeo de FMA |
| ídem con `--cpu cortex-m4` | sí, pero LLVM la considera lenta | sin fusión: sin cambio |
| Cortex-M0+, Cortex-M3, RV32IMC | no (soft-float) | sin cambio: mismo código |

Un mismo `.vral` compilado con `--fp-contract` ya no da los mismos bits en,
por ejemplo, aarch64 y Cortex-M0+. La diferencia es de pocos ULP por
operación, pero se puede propagar a través del estado CUSUM y, cerca del
umbral, cambiar el tick en que salta una alarma. Por eso es opt-in. Úsalo
cuando el binario corre en un solo tipo de CPU y la latencia importa más
que la igualdad entre targets. No lo uses si validas con replays grabados
en otro target.

## Atributos de subtarget y LTO (`--cpu` / `--features`)

Por defecto el IR no lleva `"target-cpu"`/`"target-features"`, y cada
función usa el subtarget del clang que compila el `.ll`. Con ThinLTO eso no
alcanza: el `TargetMachine` del linker recibe el CPU (`-mcpu`), pero no la
lista de features del caller. Una función sin atributos hereda entonces
todas las features nominales de ese modelo de CPU. Si el caller C,
compilado con `-march=native`, tiene alguna feature menos (lo típico en una
VM, donde el hipervisor oculta bits de CPUID), el callee no es subconjunto
del caller y el inliner lo rechaza (`conflicting target features`).

- `--cpu native`: copia exactamente el `target-cpu` y el `target-features`
  que clang pone en una función C con `-march=native` (`-mcpu=native` fuera
  de x86). Es lo que hay que usar para enlazar con LTO junto a C compilado
  así.
- `--cpu <nombre>` y `--features <lista>`: valores explícitos. Para
  `--features`, pasa la lista completa como la emite clang para C. Reemplaza
  las features del `TargetMachine` para esas funciones, y en ARM una lista
  parcial puede dejar fuera la FPU.

Estos atributos no cambian la semántica numérica. Solo eligen qué
instrucciones puede usar el backend.
