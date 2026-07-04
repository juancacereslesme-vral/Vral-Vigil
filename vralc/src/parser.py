# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: parser.py
# Convierte lista de tokens en AST

import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

_MAX_ARRAY_DIM = 1024   # dimensión máxima de array/matriz (previene OOM en codegen)
_MAX_DOMAINS   = 8      # dominios por archivo
_MAX_VERDICTS  = 32     # veredictos por dominio
_MAX_FIELDS    = 64     # campos en model/state
_MAX_EXPR_DEPTH = 64    # profundidad de paréntesis (anti stack-overflow)
_MAX_SOURCE_BYTES = 64 * 1024   # 64 KB — defensa en profundidad (la API ya cotiza 512 KB)

from lexer import Token, tokenize
from ast_nodes import *


class ParseError(Exception):
    def __init__(self, msg, token):
        super().__init__("Error sintáctico línea {}:{} — {}".format(
            token.line, token.col, msg))
        self.token = token

class Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self._paren_depth = 0   # profundidad de paréntesis anidados (anti stack-overflow)

    def peek(self):
        return self.tokens[self.pos]

    def advance(self):
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def expect(self, type_):
        t = self.peek()
        if t.type != type_:
            raise ParseError(
                "esperaba '{}', encontró '{}'".format(type_, t.value), t)
        return self.advance()

    def check(self, *types):
        return self.peek().type in types

    # tokens que pueden aparecer como identificadores en expresiones
    def is_ident_like(self):
        return self.peek().type in (
            "IDENT", "PAYLOAD", "MODEL", "TRANSITION",
            "COHERENCE", "VERDICTS", "TRUE", "FALSE", "STATE"
        )

    def _parse_dim(self, tok) -> int:
        try:
            v = int(float(tok.value))
        except (OverflowError, ValueError):
            raise ParseError("dimensión demasiado grande", tok)
        if v < 1 or v > _MAX_ARRAY_DIM:
            raise ParseError("dimensión debe ser 1..{} (recibió {})".format(_MAX_ARRAY_DIM, v), tok)
        return v

    def parse_type(self):
        t = self.expect("TYPE")
        if self.check("LBRACKET"):
            self.advance()
            n = self.expect("NUMBER")
            if self.check("COMMA"):
                self.advance()
                m = self.expect("NUMBER")
                self.expect("RBRACKET")
                return TypeMatrix(TypeScalar(t.value),
                                  self._parse_dim(n), self._parse_dim(m))
            self.expect("RBRACKET")
            return TypeArray(TypeScalar(t.value), self._parse_dim(n))
        return TypeScalar(t.value)

    def parse_expr_primary(self):
        t = self.peek()
        if t.type == "TRUE":
            self.advance()
            return ExprBool(True)
        if t.type == "FALSE":
            self.advance()
            return ExprBool(False)
        if t.type == "NUMBER":
            self.advance()
            return ExprNumber(float(t.value))
        if t.type == "MINUS":
            self.advance()
            operand = self.parse_expr_primary()
            return ExprUnaryOp("-", operand)
        if t.type == "LPAREN":
            self._paren_depth += 1
            if self._paren_depth > _MAX_EXPR_DEPTH:
                raise ParseError("expresión demasiado anidada (máx {})".format(_MAX_EXPR_DEPTH), t)
            self.advance()
            expr = self.parse_expr()
            self.expect("RPAREN")
            self._paren_depth -= 1
            return expr
        if self.is_ident_like():
            name = self.advance().value
            if self.check("LPAREN"):
                self.advance()
                args = []
                while not self.check("RPAREN"):
                    args.append(self.parse_expr())
                    if self.check("COMMA"):
                        self.advance()
                self.expect("RPAREN")
                return ExprCall(name, args)
            expr = ExprName(name)
            while self.check("DOT"):
                self.advance()
                field = self.advance().value
                expr = ExprField(expr, field)
            if self.check("LBRACKET"):
                self.advance()
                idx = self.parse_expr()
                self.expect("RBRACKET")
                expr = ExprIndex(expr, idx)
            return expr
        raise ParseError("expresión inesperada '{}'".format(t.value), t)

    def parse_expr_mul(self):
        left = self.parse_expr_primary()
        while self.check("STAR", "SLASH"):
            op = self.advance().value
            right = self.parse_expr_primary()
            left = ExprBinOp(op, left, right)
        return left

    def parse_expr_add(self):
        left = self.parse_expr_mul()
        while self.check("PLUS", "MINUS"):
            op = self.advance().value
            right = self.parse_expr_mul()
            left = ExprBinOp(op, left, right)
        return left

    def parse_expr(self):
        left = self.parse_expr_add()
        if self.check("LT", "GT", "LE", "GE", "EQ", "NEQ"):
            op = self.advance().value
            right = self.parse_expr_add()
            return ExprBinOp(op, left, right)
        return left

    def parse_transition_body(self):
        stmts = []
        rules = []
        while not self.check("END", "EOF"):
            if self.check("GUARD"):
                self.advance()
                condition = self.parse_expr()
                stmts.append(StmtGuard(condition))
            elif self.check("ELSE"):
                self.advance()
                self.expect("ARROW")
                verdict = self.expect("NAME").value
                rules.append(TransitionRule(None, verdict))
            elif self.check("STATE") and self.pos + 3 < len(self.tokens) and                  self.tokens[self.pos + 1].type == "DOT" and                  self.tokens[self.pos + 3].type == "STATEASSIGN":
                # update de estado: state.<field> := expr
                self.advance()              # STATE
                self.expect("DOT")
                field = self.advance().value
                self.expect("STATEASSIGN")
                value = self.parse_expr()
                stmts.append(StmtStateUpdate(field, value))
            elif self.is_ident_like() and self.pos + 1 < len(self.tokens) and                  self.tokens[self.pos + 1].type == "ASSIGN":
                name = self.advance().value
                self.advance()  # consumir ASSIGN
                value = self.parse_expr()
                stmts.append(StmtLet(name, value))
            else:
                cond = self.parse_expr()
                self.expect("ARROW")
                verdict = self.expect("NAME").value
                rules.append(TransitionRule(cond, verdict))
        return stmts, rules


    def parse_transition_rules(self):
        stmts, rules = self.parse_transition_body()
        return rules

    def parse_domain(self):
        self.expect("DOMAIN")
        name = self.expect("NAME").value
        node = DomainNode(name=name)

        while not self.check("END", "EOF"):
            t = self.peek()
            if t.type == "VERDICTS":
                self.advance()
                names = []
                while self.check("NAME"):
                    if len(names) >= _MAX_VERDICTS:
                        raise ParseError("demasiados veredictos (máx {})".format(_MAX_VERDICTS), self.peek())
                    names.append(self.advance().value)
                node.verdicts = DeclVerdict(names)
            elif t.type == "PAYLOAD":
                self.advance()
                node.payload = DeclPayload(self.parse_type())
            elif t.type == "MODEL":
                self.advance()
                mname = self.expect("NAME").value
                fields = []
                while not self.check("END", "EOF"):
                    if len(fields) >= _MAX_FIELDS:
                        raise ParseError("demasiados campos en model (máx {})".format(_MAX_FIELDS), self.peek())
                    fname = self.advance().value
                    ftype = self.parse_type()
                    fields.append(DeclModelField(fname, ftype))
                self.expect("END")
                node.model = DeclModel(mname, fields)
            elif t.type == "TRANSITION":
                self.advance()
                param_tok = self.expect("IDENT")
                param = param_tok.value
                param_neighbors = None
                # El parametro 'neighbors' (opcional) va en la MISMA línea que
                # 'transition c'. Si el siguiente IDENT está en otra línea, es
                # el cuerpo (p.ej. una regla 'distancia(...) -> A'), NO el param.
                # Antes esto se comía el nombre de la primera función del cuerpo.
                nxt = self.peek()
                if nxt.type == "IDENT" and nxt.line == param_tok.line and                    self.pos + 1 < len(self.tokens) and                    self.tokens[self.pos + 1].type != "ASSIGN":
                    param_neighbors = self.advance().value
                stmts, rules = self.parse_transition_body()
                self.expect("END")
                node.transition = DeclTransition(
                    param=param,
                    rules=rules,
                    stmts=stmts,
                    param_neighbors=param_neighbors
                )
            elif t.type == "STATE":
                self.advance()
                sname = self.expect("NAME").value
                fields = []
                while not self.check("END", "EOF"):
                    if len(fields) >= _MAX_FIELDS:
                        raise ParseError("demasiados campos en state (máx {})".format(_MAX_FIELDS), self.peek())
                    fname = self.advance().value
                    ftype = self.parse_type()
                    fields.append(DeclModelField(fname, ftype))
                self.expect("END")
                node.state = DeclState(sname, fields)
            elif t.type == "NEIGHBORHOOD":
                self.advance()
                kind_tok = self.advance()
                if kind_tok.value not in ("spatial", "temporal"):
                    raise ParseError(
                        "neighborhood debe ser 'spatial' o 'temporal'",
                        kind_tok)
                max_n = 8  # default
                nxt = self.peek()
                if nxt.type == "IDENT" and nxt.value == "max":
                    self.advance()  # consume "max"
                    n_tok = self.expect("NUMBER")
                    max_n = int(float(n_tok.value))
                    if max_n < 1 or max_n > 256:
                        raise ParseError(
                            "neighborhood max debe ser 1..256", n_tok)
                node.neighborhood = DeclNeighborhood(kind=kind_tok.value,
                                                     max_n=max_n)
            elif t.type == "COHERENCE":
                self.advance()
                p1 = self.expect("IDENT").value
                p2 = self.expect("IDENT").value
                body = self.parse_expr()
                self.expect("END")
                node.coherence = DeclCoherence(p1, p2, body)
            else:
                raise ParseError("sección desconocida '{}'".format(t.value), t)

        self.expect("END")
        return node

    def parse(self):
        domain = self.parse_domain()
        self.expect("EOF")
        return ProgramNode(domain=domain)


def parse_source(source: str, source_file: str = "") -> ProgramNode:
    tokens = tokenize(source)
    parser = Parser(tokens)
    program = parser.parse()
    program.source_file = source_file
    errors = program.domain.validate_structure()
    if errors:
        raise ParseError(errors[0], Token("EOF", "", 0, 0))
    return program


def parse_source_multi(source: str, source_file: str = "") -> list:
    """Parsea un archivo con uno o más dominios. Devuelve lista de ProgramNode."""
    if len(source.encode("utf-8", errors="replace")) > _MAX_SOURCE_BYTES:
        raise ParseError("spec demasiado grande (máx {} KB)".format(_MAX_SOURCE_BYTES // 1024),
                         Token("EOF", "", 0, 0))
    tokens = tokenize(source)
    parser = Parser(tokens)
    programs = []
    while not parser.check("EOF"):
        if len(programs) >= _MAX_DOMAINS:
            raise ParseError("demasiados dominios en un archivo (máx {})".format(_MAX_DOMAINS),
                             parser.peek())
        domain = parser.parse_domain()
        errors = domain.validate_structure()
        if errors:
            raise ParseError(errors[0], Token("EOF", "", 0, 0))
        prog = ProgramNode(domain=domain, source_file=source_file)
        programs.append(prog)
    if not programs:
        raise ParseError("archivo sin dominios", Token("EOF", "", 0, 0))
    return programs


if __name__ == "__main__":
    source = """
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
    from ast_nodes import ast_to_str
    program = parse_source(source, "test")
    print("=== Parse exitoso ===")
    print(ast_to_str(program))
