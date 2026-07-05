# Soak test — protocolo y resultados

Complementa `vigil/tests/bench_cwru_3d.c` (latencia sobre 10^5 iteraciones)
con una corrida larga (default 10^8 ticks) diseñada para exponer lo que un
benchmark corto no puede: corrupción de memoria fuera del contrato ABI,
divergencia numérica del estado bajo entradas adversariales, y degradación
de latencia a lo largo del tiempo.

Artefacto bajo prueba: `examples/motor_health.vral` (VIGIL CWRU 3D),
compilado a `.so` y llamado vía `dlopen`/`dlsym`, exactamente como
`bench_cwru_3d.c`. El soak test no valida el modelo estadístico (eso lo
hace el diff-test contra la referencia NumPy) — valida el **runtime
compilado**: ¿mantiene sus garantías de memoria y finitud sobre millones
de ticks?

## Invariantes verificados

**1. Canarios alrededor del buffer de estado.**
`state Cusum { s }` son 4 bytes (1 float). El harness reserva
`float buf[8 + 1 + 8]`, coloca el puntero de estado en el medio, y llena
los 8 floats de guarda a cada lado con el patrón `0xDEADBEEF`. Verificado
en cada tick: si el `.so` escribiera un solo byte fuera de los 4 que el
ABI le promete, el canario cambia. Esto valida en runtime el axioma A4
(estado caller-owned, tamaño fijo) que `verify_axioms.py` verifica
estáticamente sobre el disassembly.

**2. Finitud del estado bajo inyección adversarial.**
Cada 10^6 ticks, un tick usa un payload corrupto en lugar de datos
sintéticos normales. Seis variantes, rotando:

| # | Variante | Payload |
|---|---|---|
| 0 | NaN, 1 canal | `[NaN, mean1, mean2]` |
| 1 | Inf, 1 canal | `[mean0, Inf, mean2]` |
| 2 | denormal | `[mean0, mean1, 1e-40]` |
| 3 | salto ×1000 | `mean * 1000` en los 3 canales |
| 4 | Inf, 3 canales | `[Inf, Inf, Inf]` |
| 5 | NaN, 3 canales | `[NaN, NaN, NaN]` |

Tras cada tick adversarial se chequea `isfinite(state.s)`.

**3. Jitter por bloques.** `clock_gettime(CLOCK_MONOTONIC)` cada 10.000
ticks; se reporta min/p50/p99/max del ns/tick promedio por bloque sobre
toda la corrida.

**4. Ausencia de crash.** Un segfault o abort en 10^8 ticks es, por sí
solo, una falla del test (exit code ≠ 0 por señal en vez de por el
`return` explícito del programa).

## Resultado (2026-07-05, WSL2/x86-64, clang -O2, 10^8 ticks)

```
Ticks corridos                    : 100000000
Duración total                     : 3.29 s
Lotes adversariales                : 99
Violaciones de canario              : 0
Estado no-finito tras adversarial   : 0
Estado quedó poisoned sin recuperar : no

--- JITTER (ns/tick, bloques de 10000) ---
min : 27.81
p50 : 29.12
p99 : 81.09
max : 443.38
```

**0 violaciones de canario** sobre 10^8 ticks — sin evidencia de escritura
fuera del contrato ABI.

**0 eventos de estado no-finito**, incluyendo las variantes 4 y 5 (los 3
canales en Inf/NaN simultáneamente). Esto no es un axioma garantizado por
diseño del lenguaje — es una propiedad **observada** de este modelo
calibrado específico, y depende de un detalle no obvio:

> `state.s := max(0.0, decay*state + score - k)` compila a
> `llvm.maxnum.f32`, cuya semántica IEEE 754 ignora NaN si el otro
> operando es finito. Cuando el payload es adversarial, `mahalanobis`
> casi siempre degenera a NaN (no a Inf puro) porque `inv_cov` tiene
> términos fuera de la diagonal con signo negativo (p.ej. `-2450.6339`):
> la forma cuadrática combina términos `+Inf` y `-Inf` que se cancelan a
> `NaN` en la suma, incluso con los 3 canales en Inf. `maxnum` filtra ese
> NaN y el acumulador vuelve a 0 en el mismo tick.

**Esto no generaliza automáticamente a cualquier modelo VIGIL.** Un
`inv_cov` sin términos cruzados de signo mixto (por ejemplo, una matriz
diagonal pura con todas las entradas positivas) podría producir un
`mahalanobis` = Inf puro en vez de NaN, y ese Inf **sí sobrevive a
`maxnum`** (`max(finito, Inf) = Inf`, sin filtrado — a diferencia de NaN,
Inf no se descarta), envenenando el acumulador permanentemente hasta que
alguien reinicie el estado. Antes de calibrar un nuevo dominio VIGIL con
una matriz de covarianza distinta, re-correr este soak test contra ese
`.so` específico para confirmar que la propiedad se sostiene.

**Recomendación pendiente, no aplicada:** los dominios ARGOS (`test_argos.vral`)
ya declaran `anynonfinite(c.payload) -> INVALIDO` como primera regla de
`transition`, cerrando este caso explícitamente en el nivel del lenguaje
en vez de depender de una casualidad aritmética de `inv_cov`. El dominio
VIGIL (`examples/motor_health.vral`) no tiene ese guard. Agregarlo
requeriría recompilar y re-evaluar el modelo calibrado (cambia el
comportamiento sobre payload no-finito) — se deja como decisión del
autor, no se modifica la spec validada sin su aprobación.

**Jitter estable** — p50/min dentro de ~5% (29.1 vs 27.8 ns/tick), p99
compatible con ruido normal del scheduler del host (no es hardware
dedicado ni RTOS). El máximo aislado de 443 ns en 10.000 bloques es un
outlier consistente con una interrupción del sistema operativo, no con
degradación sostenida — no hay tendencia creciente a lo largo de la
corrida.

## Resultado bajo valgrind --memcheck (2026-07-05, WSL2/x86-64)

`ADV_EVERY=10^6` fijo en el código: con `N=10^6` exactos el primer lote
adversarial cae justo fuera de rango (`t` corre `0..N-1`), así que se
corrió con `N=6.000.001` para ejercitar las 6 variantes al menos una vez
cada una dentro de un tiempo razonable (valgrind añade ~27x de overhead:
~750-900 ns/tick vs. ~28-30 ns/tick nativo).

```
valgrind --error-exitcode=1 --leak-check=full /tmp/soak 6000001 /tmp/motor_health_cwru_3d.so
...
Lotes adversariales                : 6
Violaciones de canario              : 0
Estado no-finito tras adversarial   : 0
Estado quedó poisoned sin recuperar : no
...
==1346== HEAP SUMMARY:
==1346==     in use at exit: 0 bytes in 0 blocks
==1346==   total heap usage: 10 allocs, 10 frees, 17,487 bytes allocated
==1346== All heap blocks were freed -- no leaks are possible
==1346== ERROR SUMMARY: 0 errors from 0 contexts (suppressed: 0 from 0)
```

**0 errores de memcheck, 0 leaks, exit code 0.** Confirma en runtime, con
instrumentación de memoria, lo mismo que las corridas nativas: sin
lecturas/escrituras fuera de rango, sin uso de memoria no inicializada,
sin fugas — consistente con el axioma A1 (sin heap en el hot path; los
10 allocs/frees son del harness — `malloc` del buffer de jitter y libc —
no del `.so` compilado).

## Cómo reproducir

```bash
# Compilar el artefacto de referencia
python3 vralc/src/compiler.py examples/motor_health.vral --emit-lib -o /tmp/motor_health_cwru_3d.so

# Compilar y correr el soak test
clang -O2 vralc/tests/soak_test.c -o /tmp/soak -ldl -lm
/tmp/soak 100000000 /tmp/motor_health_cwru_3d.so

# Variante memcheck — usar N >= 6.000.001 para cubrir las 6 variantes adversariales
valgrind --error-exitcode=1 --leak-check=full /tmp/soak 6000001 /tmp/motor_health_cwru_3d.so
```
