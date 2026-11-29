# Axiomas y su verificación

| Axioma | Qué garantiza | Cómo se verifica |
|---|---|---|
| A1 | Sin allocación dinámica en el hot path | ausencia de símbolos malloc/free/calloc/realloc en el disassembly |
| A2 | Sin syscalls ni libc/libm | ausencia de instrucciones syscall/svc/ecall **y** de símbolos sin resolver en el ELF. En softfloat se admiten solo rutinas de compiler-rt (`__addsf3`, `__aeabi_*`…), que se reportan RUNTIME |
| A3 | Branchless / O(1) — solo hard-float | ausencia de saltos condicionales en las funciones `*transition*`; softfloat reporta SOFTFLOAT, no PASS |
| A4 | Estado caller-owned | por diseño del ABI |

```bash
python3 vralc/tools/verify_axioms.py
```

Se verifican dos specs × cinco targets: una de referencia (Mahalanobis + CUSUM)
y una con vecindad (`nb_*`, `min`/`max`/`sqrt`).

## Cómo los sostiene el codegen

- `max`/`min`: `llvm.maxnum`/`minnum` solo en x86-64 y AArch64, donde hay
  instrucción. En el resto (ARMv7, Cortex-M, RISC-V) se emiten con `fcmp` +
  `select`, porque el intrínseco se bajaría a `fmaxf`/`fminf` de libm.
- `sqrt`: `llvm.sqrt` donde hay FPU. Sin FPU (Cortex-M3/M0+, RV32IMC) se emite
  por software (estimación por bits + 3 iteraciones de Newton en float, 4 en
  double; ≤ 1 ulp en float32), porque el intrínseco se bajaría a `sqrtf`.
- Vecindad: ningún `select` de float depende de una condición entera (x86 no
  tiene cmov para SSE y lo convierte en saltos); los vecinos fuera de rango se
  leen de un relleno constante con el neutro de la operación.
