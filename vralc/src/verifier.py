# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: verifier.py
# Verifica axiomas VRAL sobre el AST
# Si algo viola un axioma, error antes de generar código

import re
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

# Identificadores válidos: letra/guion_bajo + alfanum, máx 64 chars.
# Previene inyección de identificadores arbitrarios en el IR de LLVM.
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

def _valid_ident(name: str) -> bool:
    return bool(_IDENT_RE.match(name))

from ast_nodes import *
from intrinsics import INTRINSICS

class VerifierError(Exception):
    def __init__(self, msg):
        super().__init__("Error de axioma — {}".format(msg))

# Builtins permitidos y su aridad: derivados del REGISTRO único (intrinsics.py).
# El verifier solo necesita nombres + aridad; el codegen tiene los emisores. Así
# verifier y codegen no se desincronizan (antes eran dos listas hardcodeadas que
# había que mantener a mano). acf_lag/stickiness quedan FUERA del registro a
# propósito (con estado, no expresables como builtin puro de una cápside).
BUILTIN_FUNCTIONS = set(INTRINSICS)
BUILTIN_ARITY = {name: spec.arity for name, spec in INTRINSICS.items()}

VALID_TYPES = {"Float32", "Float64", "Int32", "Bool"}

class Verifier:
    def __init__(self, program: ProgramNode):
        self.program = program
        self.domain = program.domain
        self.errors = []

    def error(self, msg):
        self.errors.append(msg)

    def verify(self):
        # A2: validar nombre del dominio antes que todo lo demás
        if not _valid_ident(self.domain.name):
            raise VerifierError("nombre de dominio inválido: '{}' "
                                "(solo A-Za-z0-9_, max 64 chars)".format(self.domain.name))
        self.check_verdicts()
        self.check_payload()
        self.check_model()
        self.check_state()
        self.check_transition()
        self.check_state_updates()
        self.check_coherence()
        self.check_mahalanobis_model()
        if self.errors:
            raise VerifierError("\n  ".join(self.errors))
        return True

    def payload_size(self):
        p = self.domain.payload
        if p is not None and isinstance(p.vral_type, TypeArray):
            return p.vral_type.size
        return None

    def calls_in(self, expr, acc):
        if isinstance(expr, ExprCall):
            acc.append(expr)
            for a in expr.args:
                self.calls_in(a, acc)
        elif isinstance(expr, ExprBinOp):
            self.calls_in(expr.left, acc); self.calls_in(expr.right, acc)
        elif isinstance(expr, ExprUnaryOp):
            self.calls_in(expr.operand, acc)
        elif isinstance(expr, ExprField):
            self.calls_in(expr.obj, acc)
        elif isinstance(expr, ExprIndex):
            self.calls_in(expr.obj, acc); self.calls_in(expr.index, acc)

    def all_calls(self):
        acc = []
        t = self.domain.transition
        if t is not None:
            for stmt in (getattr(t, "stmts", None) or []):
                if isinstance(stmt, StmtGuard):
                    self.calls_in(stmt.condition, acc)
                else:
                    self.calls_in(stmt.value, acc)
            for rule in t.rules:
                if rule.condition is not None:
                    self.calls_in(rule.condition, acc)
        return acc

    def _model_matrix_field(self, expr):
        # Devuelve (nombre, TypeMatrix) si expr es `model.<campo-matriz>`, si no None.
        if isinstance(expr, ExprField) and isinstance(expr.obj, ExprName) \
                and expr.obj.name == "model":
            m = self.domain.model
            if m is not None:
                f = next((f for f in m.fields if f.name == expr.field), None)
                if f is not None and isinstance(f.vral_type, TypeMatrix):
                    return (f.name, f.vral_type)
        return None

    def check_mahalanobis_model(self):
        # mahalanobis(a, b, M): M es el 3er argumento EXPLÍCITO y debe ser una
        # matriz NxN (N = tamaño del payload) provista por el model. Genérico:
        # NO se exige un nombre concreto ('inv_cov'); cualquier campo matriz NxN
        # del model sirve. Sin esto, antes el codegen caía silenciosamente a
        # distancia euclidiana; ahora es error explícito.
        calls = [c for c in self.all_calls() if c.func == "mahalanobis"]
        if not calls:
            return
        n = self.payload_size()
        for c in calls:
            if len(c.args) != 3:
                continue  # la aridad (BUILTIN_ARITY) ya lo reporta
            mat = self._model_matrix_field(c.args[2])
            if mat is None:
                self.error("mahalanobis(a, b, M): el 3er argumento debe ser una "
                           "matriz del model (p.ej. model.inv_cov). No se computa "
                           "distancia euclidiana en su lugar.")
                continue
            name, mtype = mat
            if n is not None and (mtype.rows != n or mtype.cols != n):
                self.error("la matriz '{0}' de mahalanobis debe ser {1}x{1} para "
                           "casar con payload[{1}]; es {2}x{3}".format(
                               name, n, mtype.rows, mtype.cols))

    def check_verdicts(self):
        v = self.domain.verdicts
        if not v or len(v.names) < 2:
            self.error("Axioma A3: domain '{}' necesita al menos 2 veredictos".format(
                self.domain.name))
            return
        seen = set()
        for name in v.names:
            if not _valid_ident(name):
                self.error("nombre de veredicto inválido: '{}' "
                           "(solo A-Za-z0-9_, max 64 chars)".format(name))
            if name in seen:
                self.error("veredicto duplicado: '{}'".format(name))
            seen.add(name)

    def check_payload(self):
        p = self.domain.payload
        if p is None:
            return
        t = p.vral_type
        if isinstance(t, TypeScalar):
            if t.name not in VALID_TYPES:
                self.error("tipo inválido en payload: '{}'".format(t.name))
        elif isinstance(t, TypeArray):
            if t.element_type.name not in VALID_TYPES:
                self.error("tipo inválido en payload: '{}'".format(t.element_type.name))
            if t.size <= 0:
                self.error("Axioma A1: tamaño de payload debe ser > 0")

    def check_model(self):
        m = self.domain.model
        if m is None:
            return
        if not _valid_ident(m.name):
            self.error("nombre de model inválido: '{}' "
                       "(solo A-Za-z0-9_, max 64 chars)".format(m.name))
        if len(m.fields) == 0:
            self.error("model '{}': debe tener al menos un campo".format(m.name))
        seen = set()
        for f in m.fields:
            if not _valid_ident(f.name):
                self.error("nombre de campo en model inválido: '{}' "
                           "(solo A-Za-z0-9_, max 64 chars)".format(f.name))
            if f.name in seen:
                self.error("campo duplicado en model: '{}'".format(f.name))
            seen.add(f.name)
            if isinstance(f.vral_type, TypeScalar):
                if f.vral_type.name not in VALID_TYPES:
                    self.error("tipo inválido en model: '{}'".format(f.vral_type.name))
            elif isinstance(f.vral_type, TypeArray):
                if f.vral_type.element_type.name not in VALID_TYPES:
                    self.error("tipo inválido en model: '{}'".format(f.vral_type.element_type.name))
            elif isinstance(f.vral_type, TypeMatrix):
                if f.vral_type.element_type.name not in VALID_TYPES:
                    self.error("tipo inválido en model: '{}'".format(f.vral_type.element_type.name))
                if f.vral_type.rows <= 0 or f.vral_type.cols <= 0:
                    self.error("Axioma A1: dimensiones de matriz deben ser > 0")

    def check_state(self):
        # El estado threaded (A2) es un struct fijo y mutable. En el MVP
        # solo se admiten campos ESCALARES (la CUSUM incremental necesita 1
        # escalar). Arrays/matrices en estado = forma window-fold, fuera del
        # MVP (Opción B-i): se rechazan explícitamente, no en silencio.
        s = self.domain.state
        if s is None:
            return
        if not _valid_ident(s.name):
            self.error("nombre de state inválido: '{}' "
                       "(solo A-Za-z0-9_, max 64 chars)".format(s.name))
        if len(s.fields) == 0:
            self.error("state '{}': debe tener al menos un campo".format(s.name))
        # El estado se computa en el tipo base del payload (el score y la CUSUM
        # comparten precisión). Distinto tipo => mismatch en el IR.
        p = self.domain.payload
        base = None
        if p is not None:
            if isinstance(p.vral_type, TypeArray):
                base = p.vral_type.element_type.name
            elif isinstance(p.vral_type, TypeScalar):
                base = p.vral_type.name
        seen = set()
        for f in s.fields:
            if not _valid_ident(f.name):
                self.error("nombre de campo en state inválido: '{}' "
                           "(solo A-Za-z0-9_, max 64 chars)".format(f.name))
            if f.name in seen:
                self.error("campo duplicado en state: '{}'".format(f.name))
            seen.add(f.name)
            if not isinstance(f.vral_type, TypeScalar):
                self.error("Axioma A1 (MVP B-i): el campo de state '{}' debe ser "
                           "escalar; arrays/matrices (window-fold) no soportados".format(f.name))
            elif f.vral_type.name not in VALID_TYPES:
                self.error("tipo inválido en state: '{}'".format(f.vral_type.name))
            elif base is not None and f.vral_type.name != base:
                self.error("state '{}': el campo '{}' es {} pero el payload es {}; "
                           "el estado debe usar el tipo base del payload".format(
                               s.name, f.name, f.vral_type.name, base))

    def state_field_names(self):
        s = self.domain.state
        return {f.name for f in s.fields} if s is not None else set()

    def check_state_updates(self):
        # Todo 'state.<field> := expr' debe apuntar a un campo declarado del
        # state. Si no hay sección state, un update es error (A3: model es
        # inmutable, no se puede 'actualizar').
        t = self.domain.transition
        if t is None:
            return
        names = self.state_field_names()
        for stmt in (getattr(t, "stmts", None) or []):
            if isinstance(stmt, StmtGuard):
                continue
            if isinstance(stmt, StmtStateUpdate):
                if self.domain.state is None:
                    self.error("update de estado 'state.{} :=' pero el domain no "
                               "declara sección 'state'".format(stmt.field))
                elif stmt.field not in names:
                    self.error("state no tiene campo '{}'".format(stmt.field))
        # Lecturas de state.<field> en expresiones tambien deben existir.
        self._check_state_reads()

    def _check_state_reads(self):
        names = self.state_field_names()
        def walk(e):
            if isinstance(e, ExprField) and isinstance(e.obj, ExprName) and e.obj.name == "state":
                if self.domain.state is None:
                    self.error("lectura 'state.{}' pero el domain no declara 'state'".format(e.field))
                elif e.field not in names:
                    self.error("state no tiene campo '{}'".format(e.field))
            for child in self._children(e):
                walk(child)
        t = self.domain.transition
        if t is not None:
            for stmt in (getattr(t, "stmts", None) or []):
                if isinstance(stmt, StmtGuard):
                    walk(stmt.condition)
                else:
                    walk(stmt.value)
            for rule in t.rules:
                if rule.condition is not None:
                    walk(rule.condition)

    def _children(self, e):
        if isinstance(e, ExprCall):
            return list(e.args)
        if isinstance(e, ExprBinOp):
            return [e.left, e.right]
        if isinstance(e, ExprUnaryOp):
            return [e.operand]
        if isinstance(e, ExprField):
            return [e.obj]
        if isinstance(e, ExprIndex):
            return [e.obj, e.index]
        return []

    def check_transition(self):
        t = self.domain.transition
        if t is None:
            return
        verdicts = set(self.domain.verdicts.names) if self.domain.verdicts else set()
        has_else = False
        for i, rule in enumerate(t.rules):
            if rule.condition is None:
                has_else = True
                if i != len(t.rules) - 1:
                    self.error("'else' debe ser la última regla en transition")
            if rule.verdict not in verdicts:
                self.error("veredicto '{}' no declarado en verdicts".format(
                    rule.verdict))
        if not has_else:
            self.error("transition debe tener rama 'else' como última regla")
        # Primitivas de vecindad acceden %neighbors/%n_neighbors del ABI — solo
        # disponibles si la transition declara el parámetro 'neighbors'.
        NB_PRIMITIVES = ("nb_count", "nb_vote", "nb_max", "nb_min", "nb_mean")
        nb_calls = [c for c in self.all_calls() if c.func in NB_PRIMITIVES]
        if nb_calls and t.param_neighbors is None:
            names = ", ".join(sorted({c.func for c in nb_calls}))
            self.error("{} requieren 'transition c neighbors' — "
                       "declarar el parámetro neighbors en la firma de transition".format(
                           names))
        self.check_expr_no_syscalls(t.param, t.rules)

    def check_coherence(self):
        c = self.domain.coherence
        if c is None:
            return
        self.check_expr_node_no_syscalls(c.body)

    def check_expr_no_syscalls(self, param, rules):
        # Revisar TANTO las condiciones de las reglas COMO los stmts
        # (antes los stmts 'x = f(...)' no se chequeaban: un syscall ahi
        # se escapaba del Axioma A_SYS).
        t = self.domain.transition
        for stmt in (getattr(t, "stmts", None) or []):
            if isinstance(stmt, StmtGuard):
                self.check_expr_node_no_syscalls(stmt.condition)
            else:
                self.check_expr_node_no_syscalls(stmt.value)
        for rule in rules:
            if rule.condition is not None:
                self.check_expr_node_no_syscalls(rule.condition)

    @staticmethod
    def _is_bool_expr(e):
        if isinstance(e, ExprBool):
            return True
        if isinstance(e, ExprBinOp):
            return e.op in ("<", ">", "<=", ">=", "==", "!=")
        if isinstance(e, ExprCall):
            spec = INTRINSICS.get(e.func)
            return spec is not None and spec.returns_bool
        return False

    def check_expr_node_no_syscalls(self, expr):
        # Axioma A_SYS: ninguna expresión puede llamar funciones
        # fuera de las builtins permitidas
        if isinstance(expr, ExprCall):
            if expr.func not in BUILTIN_FUNCTIONS:
                self.error(
                    "Axioma A_SYS: función '{}' no permitida en el motor. "
                    "Solo se permiten: {}".format(
                        expr.func, ", ".join(sorted(BUILTIN_FUNCTIONS))))
            else:
                expected = BUILTIN_ARITY.get(expr.func)
                if expected is not None and len(expr.args) != expected:
                    self.error("'{}' espera {} argumento(s), recibió {}".format(
                        expr.func, expected, len(expr.args)))
                elif expr.func == "ind" and not self._is_bool_expr(expr.args[0]):
                    self.error("'ind' espera una comparación (a < b, a > b, ...), true/false "
                               "o un intrínseco booleano (nonfinite, anynonfinite)")
            for arg in expr.args:
                self.check_expr_node_no_syscalls(arg)
        elif isinstance(expr, ExprBinOp):
            self.check_expr_node_no_syscalls(expr.left)
            self.check_expr_node_no_syscalls(expr.right)
        elif isinstance(expr, ExprUnaryOp):
            self.check_expr_node_no_syscalls(expr.operand)
        elif isinstance(expr, ExprField):
            self.check_expr_node_no_syscalls(expr.obj)
        elif isinstance(expr, ExprIndex):
            self.check_expr_node_no_syscalls(expr.obj)
            self.check_expr_node_no_syscalls(expr.index)


def verify(program: ProgramNode) -> bool:
    v = Verifier(program)
    return v.verify()


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from parser import parse_source

    source_ok = """
domain Particulas
    verdicts VIVO MUERTO
    payload Float64[2]
    model Centroide
        mean  Float64[2]
        delta Float64
    end
    transition c
        distancia(c.payload, model.mean) < model.delta -> VIVO
        else -> MUERTO
    end
    coherence prev next
        true
    end
end
"""
    source_bad = """
domain Roto
    verdicts VIVO MUERTO
    payload Float64[2]
    model Centroide
        mean Float64[2]
        delta Float64
    end
    transition c
        open_file(c.payload) < model.delta -> VIVO
        else -> MUERTO
    end
    coherence prev next
        true
    end
end
"""
    print("=== Test 1: dominio válido ===")
    prog = parse_source(source_ok, "test_ok")
    try:
        verify(prog)
        print("OK — axiomas verificados")
    except VerifierError as e:
        print("FALLO:", e)

    print()
    print("=== Test 2: syscall detectada ===")
    prog2 = parse_source(source_bad, "test_bad")
    try:
        verify(prog2)
        print("ERROR — debería haber fallado")
    except VerifierError as e:
        print("OK — syscall bloqueada:", e)
