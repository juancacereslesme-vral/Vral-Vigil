# SPDX-License-Identifier: AGPL-3.0-only
"""
cgen.py — Backend C puro para VRAL.

Genera un .c + .h portables sin dependencia de LLVM ni clang.
El archivo resultante compila con cualquier toolchain C99:
  arm-none-eabi-gcc, riscv32-unknown-elf-gcc, gcc, clang, MSVC, Arduino IDE…

Limitaciones respecto al backend LLVM:
  - Usa sqrtf/fabsf de <math.h> (no intrínseco LLVM); requiere -lm en Linux.
  - No emite loops desenrollados para nb_* (vecindad espacial); esas
    primitivas no están disponibles en el backend C (raise CgenError).
  - Optimizaciones de bajo nivel (SIMD, LTO) quedan a cargo del compilador
    del usuario.
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from ast_nodes import (
    ProgramNode, DomainNode,
    TypeScalar, TypeArray, TypeMatrix,
    ExprNumber, ExprName, ExprField, ExprIndex, ExprCall, ExprBinOp, ExprUnaryOp,
    StmtLet, StmtStateUpdate, StmtGuard, TransitionRule,
)

class CgenError(Exception):
    pass

def _float_lit(v: float) -> str:
    """Formatea un número como literal float C (siempre con punto decimal y sufijo f)."""
    s = "{:.9g}".format(v)       # 9 cifras: un float32 vuelve exacto (8 no siempre basta)
    if "." not in s and "e" not in s:
        s += ".0"
    return s + "f"

def _int_idx(node) -> str:
    """Emite un nodo de índice de array como entero C (sin sufijo f)."""
    if isinstance(node, ExprNumber):
        v = node.value
        if v == int(v):
            return str(int(v))
        return _float_lit(v)   # índice fraccionario — inusual pero dejar que el compilador C lo rechace
    # expresión arbitraria como índice: emitir con cast implícito
    from ast_nodes import ExprBinOp, ExprName
    if isinstance(node, ExprName):
        return node.name
    if isinstance(node, ExprBinOp):
        return "({} {} {})".format(_int_idx(node.left), node.op, _int_idx(node.right))
    return str(node)  # fallback

_C_SCALAR = {"Float32": "float", "Float64": "double", "Int32": "int32_t", "Bool": "int32_t"}
_SIZEOF   = {"Float32": 4, "Float64": 8, "Int32": 4, "Bool": 4}

def _base_c(vral_type) -> str:
    if isinstance(vral_type, TypeScalar): return _C_SCALAR[vral_type.name]
    return _C_SCALAR[vral_type.element_type.name]

def _arr_len(vral_type) -> int:
    if isinstance(vral_type, TypeArray):  return vral_type.size
    if isinstance(vral_type, TypeMatrix): return vral_type.rows * vral_type.cols
    return 1

# ── Generador de expresiones C ────────────────────────────────────────────────

class _ExprEmitter:
    """Traduce nodos de expresión AST a strings de código C."""

    def __init__(self, domain: DomainNode, local_vars: set):
        self._d          = domain
        self._locals     = local_vars          # vars definidas con StmtLet
        self._model_map  = {f.name: f for f in domain.model.fields}
        self._state_map  = ({f.name: f for f in domain.state.fields}
                            if domain.state else {})
        self._state_idx  = ({f.name: i for i, f in enumerate(domain.state.fields)}
                            if domain.state else {})
        self._payload_n  = _arr_len(domain.payload.vral_type)
        self._base_c     = _base_c(domain.payload.vral_type)

    def emit(self, node) -> str:
        if isinstance(node, ExprNumber):
            v = node.value
            return _float_lit(v) if self._base_c == "float" else "{:.16g}".format(v)

        if isinstance(node, ExprName):
            name = node.name
            if name in self._locals:
                return "_v_{}".format(name)
            raise CgenError("variable '{}' no definida".format(name))

        if isinstance(node, ExprField):
            obj   = node.obj
            field = node.field
            # c.payload  → payload
            if isinstance(obj, ExprName) and obj.name == self._d.transition.param:
                if field == "payload": return "payload"
            # model.<field>  → scalar param or pointer
            if isinstance(obj, ExprName) and obj.name == "model":
                if field in self._model_map:
                    f = self._model_map[field]
                    if isinstance(f.vral_type, (TypeArray, TypeMatrix)):
                        return field          # already a pointer param
                    return field              # scalar param
            # state.<field>  → state[i]: el estado es un float[] en el orden de
            # los campos, la misma ABI que el backend LLVM y el .h generado
            if isinstance(obj, ExprName) and obj.name == "state":
                if field in self._state_map:
                    return "state[{}]".format(self._state_idx[field])
            raise CgenError("campo desconocido: {}.{}".format(
                obj.name if isinstance(obj, ExprName) else "?", field))

        if isinstance(node, ExprIndex):
            base = self.emit(node.obj)
            idx  = _int_idx(node.index)   # índice siempre entero en C
            return "{}[{}]".format(base, idx)

        if isinstance(node, ExprBinOp):
            l = self.emit(node.left)
            r = self.emit(node.right)
            op = node.op
            if op == "and": return "({} && {})".format(l, r)
            if op == "or":  return "({} || {})".format(l, r)
            return "({} {} {})".format(l, op, r)

        if isinstance(node, ExprUnaryOp):
            return "({}{})".format(node.op, self.emit(node.operand))

        if isinstance(node, ExprCall):
            return self._call(node)

        raise CgenError("nodo de expresión no soportado: {}".format(type(node).__name__))

    def _call(self, node: ExprCall) -> str:
        fn   = node.func
        args = node.args

        if fn == "mahalanobis":
            # mahalanobis(payload, mean, inv_cov)
            # → _vral_mahalanobis(payload, mean, inv_cov, n)
            a = self.emit(args[0])
            b = self.emit(args[1])
            M = self.emit(args[2])
            n = self._payload_n
            return "_vral_mahalanobis({}, {}, {}, {})".format(a, b, M, n)

        if fn == "sqrt":
            return "sqrtf({})".format(self.emit(args[0]))

        if fn == "abs":
            return "fabsf({})".format(self.emit(args[0]))

        if fn == "ind":
            # Comparación (0/1 en C) -> 0.0f/1.0f, sin operador ternario.
            return "((float)({}))".format(self.emit(args[0]))

        if fn == "max":
            return "_vral_maxf({}, {})".format(self.emit(args[0]), self.emit(args[1]))

        if fn == "min":
            return "_vral_minf({}, {})".format(self.emit(args[0]), self.emit(args[1]))

        if fn in ("norm", "dot", "distancia"):
            a = self.emit(args[0])
            b = self.emit(args[1]) if len(args) > 1 else "0"
            n = self._payload_n
            if fn == "norm":
                return "_vral_norm({}, {})".format(a, n)
            if fn == "dot":
                return "_vral_dot({}, {}, {})".format(a, b, n)
            return "_vral_dist({}, {}, {})".format(a, b, n)

        if fn == "rms":
            a = self.emit(args[0])
            n = self._payload_n
            return "_vral_rms({}, {})".format(a, n)

        if fn == "kurtosis":
            a = self.emit(args[0])
            n = self._payload_n
            return "_vral_kurtosis({}, {})".format(a, n)

        if fn == "nonfinite":
            a = self.emit(args[0])
            return "(!isfinite((double)({})))".format(a)

        if fn == "anynonfinite":
            # OR de nonfinite sobre cada elemento (antes: isfinite del puntero,
            # que no compila). '|' en vez de '||': sin cortocircuito.
            a = self.emit(args[0])
            n = self._payload_n
            return "(" + " | ".join("!isfinite((double)({}[{}]))".format(a, i)
                                    for i in range(n)) + ")"

        if fn.startswith("nb_"):
            raise CgenError(
                "intrínseco '{}' (vecindad espacial) no disponible en el backend C puro".format(fn))

        raise CgenError("intrínseco desconocido: '{}'".format(fn))


# ── Helpers matemáticos inlineados ───────────────────────────────────────────

_MATH_HELPERS = """\
/* ── helpers VRAL (generado automáticamente) ─────────────────────────────── */
#include <math.h>
#include <stdint.h>

/* max/min como en el backend LLVM (maxnum/minnum): si b es NaN, a; si a es
 * NaN, b. No compilar con -ffast-math: eliminaría la comprobación de NaN. */
static inline float _vral_maxf(float a, float b) { float m = a > b ? a : b; return (b != b) ? a : m; }
static inline float _vral_minf(float a, float b) { float m = a < b ? a : b; return (b != b) ? a : m; }

static float _vral_mahalanobis(
        const float* a, const float* b, const float* M, int n) {
    float acc = 0.0f;
    for (int i = 0; i < n; i++) {
        float di = a[i] - b[i];
        for (int j = 0; j < n; j++) {
            float dj = a[j] - b[j];
            acc += di * M[i * n + j] * dj;
        }
    }
    return sqrtf(acc > 0.0f ? acc : 0.0f);
}

static float _vral_norm(const float* a, int n) {
    float acc = 0.0f;
    for (int i = 0; i < n; i++) acc += a[i] * a[i];
    return sqrtf(acc);
}

static float _vral_dot(const float* a, const float* b, int n) {
    float acc = 0.0f;
    for (int i = 0; i < n; i++) acc += a[i] * b[i];
    return acc;
}

static float _vral_dist(const float* a, const float* b, int n) {
    float acc = 0.0f;
    for (int i = 0; i < n; i++) { float d = a[i]-b[i]; acc += d*d; }
    return sqrtf(acc);
}

static float _vral_rms(const float* buf, int n) {
    float acc = 0.0f;
    for (int i = 0; i < n; i++) acc += buf[i] * buf[i];
    return sqrtf(n > 0 ? acc / (float)n : 0.0f);
}

static float _vral_kurtosis(const float* buf, int n) {
    if (n < 2) return 0.0f;
    float mean = 0.0f;
    for (int i = 0; i < n; i++) mean += buf[i];
    mean /= (float)n;
    float m2 = 0.0f, m4 = 0.0f;
    for (int i = 0; i < n; i++) {
        float d = buf[i] - mean; float d2 = d * d;
        m2 += d2; m4 += d2 * d2;
    }
    m2 /= (float)n; m4 /= (float)n;
    return (m2 > 0.0f) ? (m4 / (m2 * m2)) : 0.0f;
}
/* ─────────────────────────────────────────────────────────────────────────── */
"""


# ── Generador principal ───────────────────────────────────────────────────────

def generate_c(program: ProgramNode) -> str:
    """Retorna el contenido completo del .c generado."""
    d    = program.domain
    name = d.name.lower()
    t    = d.transition
    bc   = _base_c(d.payload.vral_type)
    n    = _arr_len(d.payload.vral_type)

    # Construir el conjunto de variables locales (StmtLet)
    local_vars = {s.name for s in (t.stmts or []) if isinstance(s, StmtLet)}

    emitter = _ExprEmitter(d, local_vars)

    lines = []
    lines.append("/* Generado por VRAL Compiler — dominio: {} */".format(d.name))
    lines.append("/* NO EDITAR — regenerar desde {}.vral         */".format(name))
    lines.append("/* Backend: C puro (sin LLVM).                  */")
    lines.append("/* Compilar con cualquier compilador C99:        */")
    lines.append("/*   arm-none-eabi-gcc -O2 -c {}_impl.c         */".format(name))
    lines.append("/*   gcc -O2 -lm {}_impl.c -o monitor           */".format(name))
    lines.append("")
    lines.append('#include "{}.h"'.format(name))
    lines.append(_MATH_HELPERS)

    # ── transition ────────────────────────────────────────────────────────────
    params = ["{}* payload".format(bc)]
    for f in d.model.fields:
        if isinstance(f.vral_type, (TypeArray, TypeMatrix)):
            params.append("{}* {}".format(bc, f.name))
        else:
            params.append("{} {}".format(_C_SCALAR[f.vral_type.name], f.name))
    if d.state:
        params.append("{}* state".format(_C_SCALAR[d.state.fields[0].vral_type.name]))

    lines.append("int8_t {}_transition(".format(name))
    for i, p in enumerate(params):
        sep = "," if i < len(params) - 1 else ""
        lines.append("    {}{}".format(p, sep))
    lines.append(") {")

    verdicts = d.verdicts.names

    # Declarar variables locales (solo StmtLet; guard y state-update no declaran)
    for s in (t.stmts or []):
        if isinstance(s, StmtLet):
            lines.append("    {} _v_{};".format(bc, s.name))

    # Emitir sentencias en orden; guard hace early-return sin tocar el estado.
    for s in (t.stmts or []):
        if isinstance(s, StmtGuard):
            cond = emitter.emit(s.condition)
            last_v = len(verdicts)
            lines.append("    if (!({cond})) return {v};".format(cond=cond, v=last_v))
        elif isinstance(s, StmtLet):
            lines.append("    _v_{} = {};".format(s.name, emitter.emit(s.value)))
        elif isinstance(s, StmtStateUpdate):
            idx = [f.name for f in d.state.fields].index(s.field)
            lines.append("    state[{}] = {};".format(idx, emitter.emit(s.value)))

    # Reglas de veredicto
    rules = t.rules
    for i, rule in enumerate(rules):
        if rule.condition is None:
            # else branch
            idx = verdicts.index(rule.verdict) + 1
            lines.append("    return {};".format(idx))
        else:
            cond = emitter.emit(rule.condition)
            idx  = verdicts.index(rule.verdict) + 1
            kw   = "if" if i == 0 else "else if"
            lines.append("    {} ({}) return {};".format(kw, cond, idx))
    # Fallback — devolver el último veredicto si no hay else explícito
    if rules and rules[-1].condition is not None:
        lines.append("    return {};".format(len(verdicts)))

    lines.append("}")
    lines.append("")

    # ── coherence ─────────────────────────────────────────────────────────────
    lines.append("int32_t {}_coherence({}* prev, {}* next) {{".format(name, bc, bc))
    if d.coherence and d.coherence.body is not None:
        coh_emitter = _ExprEmitter(d, set())
        # El cuerpo de coherencia referencia next[i] y prev[i]
        # Redirigir ExprField para prev/next como punteros directos
        body_expr = _emit_coherence_body(d, coh_emitter)
        lines.append("    return ({}) ? 1 : 0;".format(body_expr))
    else:
        lines.append("    (void)prev; (void)next; return 1;")
    lines.append("}")
    lines.append("")

    return "\n".join(lines)


def _emit_coherence_body(domain: DomainNode, emitter: "_ExprEmitter") -> str:
    """Emite la expresión del bloque coherence como condición C."""
    body = domain.coherence.body
    # Sustituir referencias a prev/next como arrays
    return _emit_coh_expr(body, domain.coherence.param_prev, domain.coherence.param_next)


def _emit_coh_expr(node, prev_name: str, next_name: str) -> str:
    if isinstance(node, ExprNumber):
        return _float_lit(node.value)
    if isinstance(node, ExprBinOp):
        l = _emit_coh_expr(node.left, prev_name, next_name)
        r = _emit_coh_expr(node.right, prev_name, next_name)
        op = node.op
        if op == "and": return "({} && {})".format(l, r)
        if op == "or":  return "({} || {})".format(l, r)
        return "({} {} {})".format(l, op, r)
    if isinstance(node, ExprIndex):
        base = node.obj
        idx  = _int_idx(node.index)   # índice siempre entero
        if isinstance(base, ExprName):
            if base.name == next_name: return "next[{}]".format(idx)
            if base.name == prev_name: return "prev[{}]".format(idx)
        return "{}[{}]".format(_emit_coh_expr(base, prev_name, next_name), idx)
    if isinstance(node, ExprName):
        if node.name == next_name: return "next"
        if node.name == prev_name: return "prev"
        return node.name
    if isinstance(node, ExprUnaryOp):
        return "({}{})".format(node.op, _emit_coh_expr(node.operand, prev_name, next_name))
    return "1"


# ── CLI ───────────────────────────────────────────────────────────────────────

def generate_c_from_vral(source_path: str, output_path: str = None) -> int:
    """Entry point usable desde compiler.py o CLI."""
    import pathlib
    from lexer  import tokenize, LexerError
    from parser import parse_source_multi, ParseError
    from verifier import verify, VerifierError

    try:
        source = pathlib.Path(source_path).read_text()
    except FileNotFoundError:
        print("cgen: archivo no encontrado: {}".format(source_path), file=sys.stderr)
        return 1

    try:
        programs = parse_source_multi(source, source_path)
    except (LexerError, ParseError) as e:
        print("cgen: {}".format(e), file=sys.stderr)
        return 1

    for prog in programs:
        try:
            verify(prog)
        except VerifierError as e:
            print("cgen: {}".format(e), file=sys.stderr)
            return 1

    base = os.path.splitext(source_path)[0]
    out  = output_path or (base + "_impl.c")
    for prog in programs:
        try:
            c_src = generate_c(prog)
        except CgenError as e:
            print("cgen: {}".format(e), file=sys.stderr)
            return 1
        pathlib.Path(out).write_text(c_src)
        print("cgen: {} → {}".format(source_path, out))
    return 0


if __name__ == "__main__":
    sys.exit(generate_c_from_vral(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
