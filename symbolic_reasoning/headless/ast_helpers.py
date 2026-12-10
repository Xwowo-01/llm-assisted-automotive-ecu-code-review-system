"""Shared libclang cursor helpers for the fixed C11 front end."""
from clang.cindex import CursorKind as K


def children(n):
    return list(n.get_children())


def bare(n):
    while n.kind in (K.UNEXPOSED_EXPR, K.PAREN_EXPR) and len(children(n)) == 1:
        n = children(n)[0]
    return n


def ref(n):
    n = bare(n)
    return n.referenced.get_usr() if n.kind == K.DECL_REF_EXPR and n.referenced else None


def assignment(n):
    parts = children(n)
    if n.kind != K.BINARY_OPERATOR or len(parts) != 2:
        return False
    a, b = parts
    return any(t.spelling == "=" and a.extent.end.offset <= t.location.offset < b.extent.start.offset
               for t in n.get_tokens())


def called(n):
    return n.referenced.spelling if n.referenced and n.referenced.kind == K.FUNCTION_DECL else None
