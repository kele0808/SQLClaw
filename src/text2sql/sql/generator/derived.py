"""Parse the closed arithmetic grammar in Spec 06 §4.8 into SQLGlot nodes.

References are resolved from the planner's output columns. User text never
becomes a SQL identifier, function, subquery or an executable Python expression.
"""

import re
from collections.abc import Mapping

from sqlglot import exp

_TOKEN = re.compile(
    r"\s*(?:(?P<number>(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))|"
    r"(?P<ref>[a-z][a-z0-9_]*(?:@[a-z][a-z0-9_]*)?)|(?P<op>[()+*/-]))"
)


class DerivedExpressionError(ValueError):
    code = "INVALID_DERIVED_EXPR"

    def __init__(self) -> None:
        super().__init__(self.code)


class _Parser:
    def __init__(self, text: str, refs: Mapping[str, exp.Expr]):
        if len(text) > 8192:
            raise DerivedExpressionError()
        self.tokens: list[tuple[str, str]] = []
        self.index = 0
        self.refs = refs
        self.depth = 0
        position = 0
        text = text.strip()
        while position < len(text):
            match = _TOKEN.match(text, position)
            if not match:
                raise DerivedExpressionError()
            kind = match.lastgroup
            if kind is None:
                raise DerivedExpressionError()
            self.tokens.append((kind, match.group(kind)))
            position = match.end()
        if len(self.tokens) > 512:
            raise DerivedExpressionError()

    def peek(self) -> str:
        return self.tokens[self.index][1] if self.index < len(self.tokens) else ""

    def expression(self) -> exp.Expr:
        value = self.term()
        while self.peek() in ("+", "-"):
            operator = self.peek()
            self.index += 1
            value = (exp.Add if operator == "+" else exp.Sub)(this=value, expression=self.term())
        return value

    def term(self) -> exp.Expr:
        value = self.factor()
        while self.peek() in ("*", "/"):
            operator = self.peek()
            self.index += 1
            rhs = self.factor()
            if operator == "/":
                rhs = exp.Nullif(this=rhs, expression=exp.Literal.number(0))
            value = (exp.Mul if operator == "*" else exp.Div)(this=value, expression=rhs)
        return value

    def factor(self) -> exp.Expr:
        self.depth += 1
        try:
            if self.depth > 64 or self.index == len(self.tokens):
                raise DerivedExpressionError()
            kind, lexeme = self.tokens[self.index]
            self.index += 1
            if lexeme == "-":
                return exp.Neg(this=self.factor())
            if lexeme == "(":
                result = self.expression()
                if self.peek() != ")":
                    raise DerivedExpressionError()
                self.index += 1
                return exp.Paren(this=result)
            if kind == "number":
                return exp.Literal.number(lexeme)
            if kind == "ref" and lexeme in self.refs:
                return self.refs[lexeme].copy()
            raise DerivedExpressionError()
        finally:
            self.depth -= 1


def compile_derived(text: str, references: Mapping[str, exp.Expr]) -> exp.Expr:
    parser = _Parser(text, references)
    tree = parser.expression()
    if parser.index != len(parser.tokens):
        raise DerivedExpressionError()
    return tree
