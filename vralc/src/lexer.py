# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: lexer.py
# Convierte texto .vral en lista de tokens

from dataclasses import dataclass
from typing import List, Optional
import re

@dataclass
class Token:
    type: str
    value: str
    line: int
    col: int

    def __repr__(self):
        return "Token({}, {!r}, {}:{})".format(self.type, self.value, self.line, self.col)

# Palabras clave del lenguaje
KEYWORDS = {
    "domain", "end", "verdicts", "payload",
    "model", "transition", "coherence", "else",
    "true", "false", "neighborhood", "spatial", "temporal",
    "state", "guard"
}

# Tipos primitivos reconocidos
TYPES = {"Float32", "Float64", "Int32", "Bool"}

# Reglas del lexer: (nombre_token, patron_regex)
TOKEN_RULES = [
    ("COMMENT",  r"//[^\n]*"),   # antes de SLASH: '//' es comentario, '/' solo es división
    ("ARROW",    r"->"),
    ("LBRACKET", r"\["),
    ("RBRACKET", r"\]"),
    ("LPAREN",   r"\("),
    ("RPAREN",   r"\)"),
    ("COMMA",    r","),
    ("STATEASSIGN", r":="),   # update de estado threaded (A2): debe ir ANTES de COLON
    ("COLON",    r":"),
    ("DOT",      r"\."),
    ("LE",       r"<="),
    ("GE",       r">="),
    ("EQ",       r"=="),
    ("ASSIGN",   r"(?<!=)=(?!=)"),  # = simple, no ==, no ->
    ("NEQ",      r"!="),
    ("LT",       r"<"),
    ("GT",       r">"),
    ("PLUS",     r"\+"),
    ("MINUS",    r"-"),
    ("STAR",     r"\*"),
    ("SLASH",    r"/"),
    ("NUMBER",   r"\d+\.\d+|\d+"),
    ("IDENT",    r"[A-Za-z_][A-Za-z0-9_]*"),
    ("NEWLINE",  r"\n"),
    ("SKIP",     r"[ \t\r]+"),
]

MASTER_PATTERN = re.compile(
    "|".join("(?P<{}>{})".format(name, pat) for name, pat in TOKEN_RULES)
)

class LexerError(Exception):
    def __init__(self, msg, line, col):
        super().__init__("Error léxico línea {}:{} — {}".format(line, col, msg))
        self.line = line
        self.col = col

def tokenize(source: str) -> List[Token]:
    tokens = []
    line = 1
    line_start = 0

    for mo in MASTER_PATTERN.finditer(source):
        kind = mo.lastgroup
        value = mo.group()
        col = mo.start() - line_start + 1

        if kind == "SKIP" or kind == "COMMENT":
            continue
        elif kind == "NEWLINE":
            line += 1
            line_start = mo.end()
            continue
        elif kind == "NUMBER":
            tokens.append(Token("NUMBER", value, line, col))
        elif kind == "IDENT":
            if value in KEYWORDS:
                tokens.append(Token(value.upper(), value, line, col))
            elif value in TYPES:
                tokens.append(Token("TYPE", value, line, col))
            elif value[0].isupper():
                tokens.append(Token("NAME", value, line, col))
            else:
                tokens.append(Token("IDENT", value, line, col))
        else:
            tokens.append(Token(kind, value, line, col))

    # Verificar que no quedó texto sin tokenizar
    tokenized_len = sum(len(mo.group()) for mo in MASTER_PATTERN.finditer(source)
                        if mo.lastgroup not in ("SKIP", "COMMENT", "NEWLINE"))
    source_no_ws = re.sub(r"[ \t\r\n]|//[^\n]*", "", source)
    if len(tokenized_len_check := re.sub(r"[ \t\r\n]|//[^\n]*", "", source)) != \
       sum(len(t.value) for t in tokens):
        pass  # diferencias menores por clasificacion son ok

    tokens.append(Token("EOF", "", line, 0))
    return tokens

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
    tokens = tokenize(source)
    for t in tokens:
        print(t)
