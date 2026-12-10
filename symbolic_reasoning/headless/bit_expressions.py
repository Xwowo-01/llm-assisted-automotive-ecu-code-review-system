"""Tokenize KLEE scripts and retain declarative SMT commands."""
import re


TOKEN = re.compile(r';[^\n]*|\(|\)|\|[^|]*\||"(?:""|[^"])*"|[^\s();]+')


def expressions(script):
    stack = [[]]
    for match in TOKEN.finditer(script):
        token = match[0]
        if token.startswith(";"):
            continue
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) < 2:
                raise ValueError("Unbalanced SMT expression")
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(token)
    if len(stack) != 1:
        raise ValueError("Unclosed SMT expression")
    return stack[0]


def assertion_script(script):
    """Pass only declarations and assertions to the SMT parser, never a query."""
    start, depth, command = 0, 0, None
    parts = []
    allowed = {"set-logic", "declare-const", "declare-fun", "define-fun", "declare-sort", "define-sort", "assert"}
    ignored = {"set-info", "set-option", "check-sat", "exit", "get-model", "get-value"}
    for match in TOKEN.finditer(script):
        token = match[0]
        if token.startswith(";"):
            continue
        if token == "(":
            if depth == 0:
                start, command = match.start(), None
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced SMT command")
            if depth == 0:
                if command in allowed:
                    parts.append(script[start:match.end()])
                elif command not in ignored:
                    raise ValueError("Unsupported SMT command: " + str(command))
        elif depth == 1 and command is None:
            command = token
        elif depth <= 0:
            raise ValueError("Invalid top-level SMT syntax")
    if depth:
        raise ValueError("Unbalanced SMT command")
    return "\n".join(parts)
