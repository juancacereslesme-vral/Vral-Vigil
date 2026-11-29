# SPDX-License-Identifier: AGPL-3.0-only
# vralc - Registro central de intrínsecos certificados de VRAL
#
# FUENTE ÚNICA DE VERDAD de "qué primitivas existen". El verifier lee de aquí
# (nombres + aridad); el codegen registra los emisores (cuerpo + llamada).
#
# Cada intrínseco es una primitiva DESENROLLADA en compilación: sin allocación,
# sin syscalls, IR escalar/SSA. Ese es el portón de certificación — todo lo que
# entra aquí preserva los axiomas por construcción. Agregar una primitiva nueva:
#   1) una entrada en INTRINSICS (abajo),
#   2) su emisor de llamada en codegen.py (y de cuerpo si needs_body),
#   3) su registro en los dicts de CodeGen,
#   4) su impl de referencia en un diff-test (la barra de fidelidad).
#
# Quedan FUERA a propósito primitivas con estado no expresables como builtin puro
# de una sola cápside (p.ej. acf_lag/stickiness): el verifier las aceptaría pero el
# codegen no las entrega → se prometería algo que no se cumple.


class IntrinsicSpec:
    __slots__ = ("name", "arity", "returns_bool", "needs_body")

    def __init__(self, name, arity, returns_bool=False, needs_body=False):
        self.name = name
        self.arity = arity
        # returns_bool: devuelve i1 (camino INVALIDO) — nonfinite/anynonfinite.
        self.returns_bool = returns_bool
        # needs_body: emite una @define helper (distancia/dot/norm/mahalanobis);
        #   los demás son intrínsecos LLVM inline (sqrt/abs/max/min).
        self.needs_body = needs_body


# Cota estática del bucle desenrollado en nb_vote (A_SYS: sin loops dinámicos).
# El orquestador garantiza n_neighbors <= NB_MAX; iteraciones i>=n_neighbors
# se enmascaran con select (contribuyen 0.0 al conteo).
NB_MAX = 8

# El ORDEN importa: los needs_body se emiten en este orden (IR estable).
INTRINSICS = {s.name: s for s in [
    IntrinsicSpec("distancia",    2, needs_body=True),
    IntrinsicSpec("dot",          2, needs_body=True),
    IntrinsicSpec("norm",         1, needs_body=True),
    IntrinsicSpec("mahalanobis",  3, needs_body=True),
    IntrinsicSpec("rms",          1, needs_body=True),
    IntrinsicSpec("kurtosis",     1, needs_body=True),
    IntrinsicSpec("sqrt",         1),
    IntrinsicSpec("abs",          1),
    IntrinsicSpec("max",          2),
    IntrinsicSpec("min",          2),
    IntrinsicSpec("nonfinite",    1, returns_bool=True),
    IntrinsicSpec("anynonfinite", 1, returns_bool=True),
    # ind(cond) -> 1.0 si la condición se cumple, 0.0 si no (NaN en una
    # comparación ordenada = no se cumple). El argumento debe ser una
    # comparación, true/false o un intrínseco booleano (lo comprueba el
    # verifier). Es uitofp del i1, sin select de floats: el mismo patrón que
    # nb_vote, sin saltos. Lo usa el bloque `alarm` (vralc/src/alarm.py).
    IntrinsicSpec("ind",          1),
    # Reducción de vecindad (consenso cross-dominio). Solo válidas en
    # 'transition c neighbors'. El codegen emite IR inline sin @define helper
    # (acceden %neighbors/%n_neighbors del scope de @transition).
    # Todas operan sobre elem[0] de cada vecino (el campo "score" por convención).
    # El bucle se desenrolla hasta domain.neighborhood.max_n (A_SYS: sin loops dinámicos).
    IntrinsicSpec("nb_count",     0),  # -> float: n_neighbors como float
    IntrinsicSpec("nb_vote",      1),  # -> float: cuenta vecinos con elem[0] >= threshold
    IntrinsicSpec("nb_max",       0),  # -> float: máximo de elem[0] sobre vecinos válidos
    IntrinsicSpec("nb_min",       0),  # -> float: mínimo de elem[0] sobre vecinos válidos
    IntrinsicSpec("nb_mean",      0),  # -> float: media de elem[0] (0.0 si n=0)
]}
