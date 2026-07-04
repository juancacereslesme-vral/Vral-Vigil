# vralc — el compilador de VRAL

Compila un **dominio** VRAL (`.vral`) a una librería nativa (`.so`) vía LLVM IR.
El kernel resultante no hace allocación ni syscalls (lo impone el verifier), y su
estado se hila por fuera. Ver el panorama del proyecto en [`../README.md`](../README.md).

## La forma de un dominio

Un archivo `.vral` declara un dominio completo. Ejemplo mínimo
([`tests/test_particulas.vral`](tests/test_particulas.vral)):

```
domain Particulas
    verdicts VIVO MUERTO            // los veredictos posibles (N-vías)
    neighborhood spatial            // spatial | temporal
    payload Float64[2]              // el dato de entrada por tick
    model Centroide                 // parámetros inmutables (M_F)
        mean  Float64[2]
        delta Float64
    end
    transition c                    // c = la cápside; decide el veredicto
        distancia(c.payload, model.mean) < model.delta -> VIVO
        else -> MUERTO
    end
    coherence prev next             // invariante entre generaciones
        true
    end
end
```

## Las secciones

| Sección | Para qué | Notas |
|---------|----------|-------|
| `verdicts A B C` | Salidas discretas posibles | Se emiten en orden como cadena de `select` |
| `neighborhood spatial\|temporal` | Tipo de vecindad del dominio | |
| `payload T[N]` | Entrada por tick | `Float32`/`Float64`, vector `[N]` |
| `model Nombre … end` | Parámetros **inmutables** (el `M_F`) | escalares, vectores `[N]`, matrices `[N,M]` |
| `state Nombre … end` | Estado **mutable** hilado por fuera | escalar; opcional (sólo si hay A2/CUSUM) |
| `transition c … end` | La decisión por evento | reglas `cond -> VEREDICTO`, `else -> …` |
| `coherence prev next … end` | Invariante de generación | |

## Estado (A2) — el operador `:=`

El estado se actualiza con `:=` **en orden**, antes de evaluar los veredictos. El codegen
hace load al entrar → updates → write-through antes del `ret`; el caller posee el `float*`
(por eso N cápsides concurrentes no necesitan cambiar el compilador). Ejemplo CUSUM
([`tests/test_domain_example_cusum.vral`](tests/test_domain_example_cusum.vral)):

```
state Cusum
    s Float32
end
transition c
    score = mahalanobis(c.payload, model.mean)
    state.s := max(0.0, state.s + score - model.ref - model.k)
    anynonfinite(c.payload) -> INVALIDO     // 3ª vía de seguridad ante NaN/Inf
    nonfinite(score)        -> INVALIDO
    state.s > model.h       -> ANOMALIA     // A2: shift sostenido
    score >= model.delta    -> ANOMALIA     // A3: evento-local
    else                    -> NORMAL
end
```

## Builtins

| Builtin | Qué hace | Emitido en |
|---------|----------|-----------|
| `distancia(a, b)` | Euclidiana `sqrt(Σ(a-b)²)` | `codegen.py` |
| `dot(a, b)` | Producto punto | |
| `norm(a)` | `sqrt(Σa²)` | |
| `mahalanobis(a, b, M)` | `sqrt(d·M·d)`, `d=a-b`; la matriz `M` es **arg explícito** (cualquier campo matriz NxN del model) | genérico ✓ |
| `nonfinite(x)` | `true` si NaN o ±Inf | |
| `anynonfinite(v)` | `true` si algún componente es no-finito | |
| `max(a,b)` / `min(a,b)` | vía `llvm.maxnum/minnum` | |

✓ **`mahalanobis` genérico:** la matriz es un argumento explícito (cualquier campo matriz NxN
del model, no el nombre fijo `inv_cov`), así que un dominio nuevo la usa libremente (ver
[`tests/test_generico_mahal.vral`](tests/test_generico_mahal.vral)).

**Deuda restante (siguiente paso):** los builtins siguen como if-chains hardcodeados (codegen +
whitelist del verifier). Agregar una primitiva NUEVA aún exige editar el compilador. El paso que
falta para "cero edición de compilador por dominio" es un **registro de intrínsecos certificados**
(tabla data-driven: `{nombre, aridad, regla-de-tipos, emisión-desenrollada, impl-de-referencia
para diff-test}`). Cada primitiva nueva entra por ese portón de certificación, preservando los
axiomas (sin-alloc/sin-syscall/desenrollado).

## El pipeline (qué hace cada archivo en `src/`)

```
.vral ──lexer.py──► tokens ──parser.py──► AST (ast_nodes.py)
      ──verifier.py──► (impone A1 sin-alloc, A_SYS sin-syscall, tipos)
      ──codegen.py──► LLVM IR ──(llc/clang)──► .so
                       compiler.py = el driver que orquesta todo
```

| Archivo | Líneas | Rol |
|---------|-------:|-----|
| `lexer.py` | 130 | tokens + keywords |
| `parser.py` | 281 | gramática → AST |
| `ast_nodes.py` | 210 | nodos del AST |
| `verifier.py` | 372 | **impone los axiomas** (sin alloc/syscall, tipos, veredictos válidos) |
| `codegen.py` | 673 | emite LLVM IR + builtins + state-threading |
| `compiler.py` | 106 | driver `.vral → .so` |

## Compilar y testear

```bash
python3 vralc/src/compiler.py vralc/tests/test_domain_example_cusum.vral   # -> .so junto al .vral
python3 vralc/tests/diff_test.py            # fidelidad A3 (.so == referencia numpy)
python3 vralc/tests/diff_test_cusum.py      # fidelidad A2/CUSUM
```

La **fidelidad diferencial** (que el `.so` iguale la referencia) es la barra que hace
confiable al lenguaje — no "casi igual", igual.

> Nota de higiene: los `*.so` / `*.ll` en `tests/` son artefactos de build commiteados;
> deberían ir a `.gitignore`.
