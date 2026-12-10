"""Read SMT lets as a DAG. Identify known numeric circuits by their full structure."""
from hashlib import sha256

from .bit_expressions import expressions


class Formula:
    def __init__(self, script, grid_symbols, signatures=None):
        self.nodes = []
        self.ids = {}
        self.digests = []
        self.canonical_digests = []
        self.logical_operands = {}
        self.inputs = []
        self.roots = []
        self.aliases = {}
        self.grid_symbols = grid_symbols
        self.signatures = signatures or {}
        self.declarations = []
        for command in expressions(script):
            if command[0] == "assert":
                self.roots.append(self.read(command[1], {}))
            else:
                self.declarations.append(command)

    def intern(self, op, args=()):
        key = op, args
        if key in self.ids:
            return self.ids[key]
        index = len(self.nodes)
        self.ids[key] = index
        self.nodes.append(key)
        variable = op if not args and op in self.grid_symbols else None
        for child in args:
            source = self.inputs[child]
            if source is not None:
                variable = source if variable is None or variable == source else False
        self.inputs.append(variable)
        token = "@grid" if not args and op in self.grid_symbols else op
        digests = [self.digests[i] for i in args]
        if op in ("=", "and", "or", "bvand", "bvor", "bvxor", "bvadd", "bvmul"):
            digests.sort()
        digest = sha256(token.encode() + b"\0" + b"".join(digests)).digest()
        self.digests.append(digest)
        # KLEE can regroup and reorder the boolean gates of the very same
        # conversion. Only single-input circuits can be input aliases.
        canonical = digest
        if variable and args:
            parts = [self.canonical_digests[i] for i in args]
            if op in ("and", "or"):
                operands = frozenset(part for i in args for part in
                                     (self.logical_operands[i] if self.nodes[i][0] == op and i in self.logical_operands
                                      else (self.canonical_digests[i],)))
                self.logical_operands[index] = operands
                parts = sorted(operands)
            elif op in ("=", "bvand", "bvor", "bvxor", "bvadd", "bvmul"):
                parts.sort()
            canonical = sha256(token.encode() + b"\0" + b"".join(parts)).digest()
        self.canonical_digests.append(canonical)
        if variable and self.signatures:
            domain = self.grid_symbols[variable]
            match = self.signatures.get((domain, digest)) or self.signatures.get((domain, canonical))
            if match is not None:
                self.aliases[index] = (variable, match)
        return index

    def read(self, node, env):
        if isinstance(node, str):
            return env[node] if node in env else self.intern(node)
        # KLEE shares subexpressions via long chains of nested simultaneous lets.
        if node[0] == "let":
            env = env.copy()
            while node[0] == "let":
                env.update([(name, self.read(value, env)) for name, value in node[1]])
                node = node[2]
            return self.read(node, env)
        if node[0] == "_":
            return self.intern(smt(node))
        return self.intern(smt(node[0]), tuple(self.read(child, env) for child in node[1:]))

    def abbreviated(self):
        """Keep only nodes still referenced after substituting a recognized circuit."""
        needed, pending = set(), list(self.roots)
        while pending:
            idx = pending.pop()
            if idx in needed:
                continue
            needed.add(idx)
            if idx not in self.aliases:
                pending.extend(self.nodes[idx][1])
        # Quoted names cannot collide with any symbol in the input.
        prefix = "srh.path."
        while any(prefix in op for op, _ in self.nodes):
            prefix += "_"
        alias_names = {}
        decls = [smt(cmd) for cmd in self.declarations]
        bindings, terms = [], {}
        for idx in sorted(needed):
            op, args = self.nodes[idx]
            if idx in self.aliases:
                name = prefix + str(idx)
                var, pattern = self.aliases[idx]
                decls.append(f"(declare-const {name} (_ BitVec {pattern['bits']}))")
                alias_names[name] = (var, pattern)
                terms[idx] = name
            elif args:
                name = prefix + "b" + str(idx)
                bindings.append(f"(let (({name} ({op} {' '.join(terms[i] for i in args)}))) ")
                terms[idx] = name
            else:
                terms[idx] = op
        roots = " ".join(terms[i] for i in self.roots)
        if self.roots:
            decls.append("(assert " + "".join(bindings) + "(and " + roots + ")" + ")" * len(bindings) + ")")
        return "\n".join(decls), alias_names


def smt(node):
    return node if isinstance(node, str) else "(" + " ".join(map(smt, node)) + ")"
