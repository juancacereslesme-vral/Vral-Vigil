# SPDX-License-Identifier: AGPL-3.0-only
from dataclasses import dataclass
from typing import List, Optional, Union

@dataclass
class TypeScalar:
    name: str

@dataclass
class TypeArray:
    element_type: TypeScalar
    size: int

@dataclass
class TypeMatrix:
    element_type: TypeScalar
    rows: int
    cols: int

VRALType = Union[TypeScalar, TypeArray, TypeMatrix]

@dataclass
class ExprNumber:
    value: float

@dataclass
class ExprBool:
    value: bool

@dataclass
class ExprName:
    name: str

@dataclass
class ExprField:
    obj: object
    field: str

@dataclass
class ExprIndex:
    obj: object
    index: object

@dataclass
class ExprCall:
    func: str
    args: List[object]

@dataclass
class ExprBinOp:
    op: str
    left: object
    right: object

@dataclass
class ExprUnaryOp:
    op: str
    operand: object


@dataclass
class ExprLet:
    """Variable local: score = mahalanobis(c.payload, model.mean)"""
    name: str
    value: object

@dataclass
class StmtLet:
    """Asignación en transition: score = expr"""
    name: str
    value: object

@dataclass
class StmtGuard:
    """Guard en transition: guard <expr> — si falso, devuelve el último veredicto (else)
    sin actualizar el estado threaded (la cápside ruidosa/inválida se descarta)."""
    condition: object

@dataclass
class StmtStateUpdate:
    """Update de estado threaded (A2): state.<field> := expr.
    El estado NO es M_F (inmutable, A3): es el acumulador mutable de la
    vecindad temporal (p.ej. la CUSUM). Se pasa por puntero y el motor lo
    re-escribe; no hay global oculto, no hay alloc dinámica (A1)."""
    field: str
    value: object

@dataclass
class TransitionRule:
    condition: object
    verdict: str

@dataclass
class DeclVerdict:
    names: List[str]

@dataclass
class DeclPayload:
    vral_type: object

@dataclass
class DeclModelField:
    name: str
    vral_type: object

@dataclass
class DeclModel:
    name: str
    fields: List[object]

@dataclass
class DeclState:
    """Estado threaded del dominio (A2): struct de tamaño fijo, mutable,
    que el orquestador sostiene entre eventos. Solo campos escalares en el
    MVP (la CUSUM incremental necesita 1 escalar)."""
    name: str
    fields: List[object]

@dataclass
class DeclTransition:
    param: str
    rules: List[object]
    stmts: List[object] = None
    param_neighbors: object = None

@dataclass
class DeclCoherence:
    param_prev: str
    param_next: str
    body: object


@dataclass
class DeclNeighborhood:
    kind: str   # "spatial" o "temporal"
    max_n: int = 8  # cota estática del bucle desenrollado (A_SYS)

@dataclass
class DomainNode:
    name: str
    verdicts: object = None
    payload: object = None
    model: object = None
    transition: object = None
    coherence: object = None
    neighborhood: object = None
    state: object = None   # DeclState opcional (A2 / vecindad temporal)

    def validate_structure(self):
        errors = []
        for sec in ["verdicts","payload","model","transition","coherence"]:
            if getattr(self, sec) is None:
                errors.append("domain '{}': falta '{}'".format(self.name, sec))
        return errors

@dataclass
class ProgramNode:
    domain: object
    source_file: str = ""

def ast_to_str(node, indent=0) -> str:
    pad = "  " * indent
    if isinstance(node, ProgramNode):
        return "{}ProgramNode({})\n{}".format(
            pad, node.source_file,
            ast_to_str(node.domain, indent + 1))
    elif isinstance(node, DomainNode):
        parts = ["{}DomainNode({})".format(pad, node.name)]
        for sec in ["verdicts","payload","model","transition","coherence"]:
            val = getattr(node, sec)
            if val is not None:
                parts.append(ast_to_str(val, indent + 1))
        return "\n".join(parts)
    elif isinstance(node, DeclVerdict):
        return "{}DeclVerdict({})".format(pad, " ".join(node.names))
    elif isinstance(node, DeclPayload):
        return "{}DeclPayload({})".format(pad, ast_to_str(node.vral_type))
    elif isinstance(node, DeclModel):
        fields = ", ".join("{}: {}".format(f.name, ast_to_str(f.vral_type))
                           for f in node.fields)
        return "{}DeclModel({}) [{}]".format(pad, node.name, fields)
    elif isinstance(node, DeclTransition):
        rules = "\n".join(
            "{}  {} -> {}".format(
                pad,
                ast_to_str(r.condition) if r.condition else "else",
                r.verdict)
            for r in node.rules)
        return "{}DeclTransition({})\n{}".format(pad, node.param, rules)
    elif isinstance(node, DeclCoherence):
        return "{}DeclCoherence({},{}): {}".format(
            pad, node.param_prev, node.param_next, ast_to_str(node.body))
    elif isinstance(node, TypeScalar):
        return node.name
    elif isinstance(node, TypeArray):
        return "{}[{}]".format(ast_to_str(node.element_type), node.size)
    elif isinstance(node, TypeMatrix):
        return "{}[{},{}]".format(ast_to_str(node.element_type), node.rows, node.cols)
    elif isinstance(node, ExprBinOp):
        return "({} {} {})".format(
            ast_to_str(node.left), node.op, ast_to_str(node.right))
    elif isinstance(node, ExprUnaryOp):
        return "({}{})".format(node.op, ast_to_str(node.operand))
    elif isinstance(node, ExprCall):
        args = ", ".join(ast_to_str(a) for a in node.args)
        return "{}({})".format(node.func, args)
    elif isinstance(node, ExprField):
        return "{}.{}".format(ast_to_str(node.obj), node.field)
    elif isinstance(node, ExprIndex):
        return "{}[{}]".format(ast_to_str(node.obj), ast_to_str(node.index))
    elif isinstance(node, ExprName):
        return node.name
    elif isinstance(node, ExprNumber):
        return str(node.value)
    elif isinstance(node, ExprBool):
        return "true" if node.value else "false"
    else:
        return repr(node)
