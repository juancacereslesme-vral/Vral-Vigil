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
