#!/usr/bin/env python3
"""
JARI Programming Language  v2.0
--------------------------------
  jari                      start the REPL
  jari file.jari [args]     run a program
  jari compile file.jari    compile to file.jarc (pre-parsed bytecode)
  jari file.jarc            run a compiled program
  jari build file.jari      build a standalone program (.pyz + .exe if PyInstaller exists)
  jari install <path>       install a package/library into ./jari_packages
"""
import sys, os, re, math, time, json, random, pickle, zlib, shutil, subprocess
import threading, importlib.util
from functools import partial

VERSION = "2.0"
MAGIC = b"JARIC2\n"
VFS = {}  # embedded .jari files (used by standalone builds)


# ───────────────────────── errors & signals ─────────────────────────
class JariError(Exception):
    def __init__(self, msg, line=None, value=None):
        super().__init__(msg)
        self.msg, self.line, self.file = msg, line, None
        self.value = msg if value is None else value


class Signal(BaseException):
    pass


class BreakSig(Signal):
    pass


class ContinueSig(Signal):
    pass


class ReturnSig(Signal):
    def __init__(self, value):
        self.value = value


class ExitSig(Signal):
    def __init__(self, code=0):
        self.code = code


# ───────────────────────── lexer ─────────────────────────
KEYWORDS = {
    "say", "print", "set", "let", "input", "if", "elif", "else", "end", "while",
    "repeat", "for", "in", "func", "return", "break", "continue", "use", "as",
    "try", "catch", "throw", "and", "or", "not", "true", "false", "null", "then",
}
NUM_RE = re.compile(r"\d+(\.\d+)?")
ID_RE = re.compile(r"[A-Za-z_]\w*")
OPS2 = {"**", "//", "==", "!=", "<=", ">=", "+=", "-=", "*=", "/=", "&&", "||"}
OPS1 = set("+-*/%<>=()[]{},.:!")
ESC = {"n": "\n", "t": "\t", "r": "\r", "{": "\x00"}


def tokenize(src):
    toks, i, n, line, depth = [], 0, len(src), 1, 0
    while i < n:
        c = src[i]
        if c == "\n":
            if depth == 0 and toks and toks[-1][0] != "NL":
                toks.append(("NL", "\n", line))
            line += 1
            i += 1
        elif c in " \t\r":
            i += 1
        elif c == "#":
            while i < n and src[i] != "\n":
                i += 1
        elif c in "\"'":
            q, buf = c, []
            i += 1
            while True:
                if i >= n or src[i] == "\n":
                    raise JariError("Unterminated string", line)
                ch = src[i]
                if ch == q:
                    i += 1
                    break
                if ch == "\\" and i + 1 < n:
                    buf.append(ESC.get(src[i + 1], src[i + 1]))
                    i += 2
                    continue
                buf.append(ch)
                i += 1
            toks.append(("STR", "".join(buf), line))
        elif c.isdigit():
            m = NUM_RE.match(src, i)
            text = m.group()
            toks.append(("NUM", float(text) if "." in text else int(text), line))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = ID_RE.match(src, i)
            w = m.group()
            toks.append(("KW" if w in KEYWORDS else "ID", w, line))
            i = m.end()
        else:
            two = src[i:i + 2]
            if two in OPS2:
                if two == "&&":
                    toks.append(("KW", "and", line))
                elif two == "||":
                    toks.append(("KW", "or", line))
                else:
                    toks.append(("OP", two, line))
                i += 2
            elif c in OPS1:
                if c == "!":
                    toks.append(("KW", "not", line))
                else:
                    toks.append(("OP", c, line))
                    if c in "([{":
                        depth += 1
                    elif c in ")]}":
                        depth = max(0, depth - 1)
                i += 1
            else:
                raise JariError(f"Unexpected character '{c}'", line)
    if toks and toks[-1][0] != "NL":
        toks.append(("NL", "\n", line))
    toks.append(("EOF", "", line))
    return toks


# ───────────────────────── parser (tuples = AST) ─────────────────────────
class Parser:
    def __init__(self, toks):
        self.t, self.p = toks, 0

    # helpers
    def peek(self, k=0):
        return self.t[min(self.p + k, len(self.t) - 1)]

    def next(self):
        tok = self.peek()
        self.p += 1
        return tok

    def kw(self, v):
        t = self.peek()
        return t[0] == "KW" and t[1] == v

    def op(self, v):
        t = self.peek()
        return t[0] == "OP" and t[1] == v

    def expect_op(self, v):
        if not self.op(v):
            t = self.peek()
            raise JariError(f"Expected '{v}' but found '{t[1].strip() or 'end of line'}'", t[2])
        self.p += 1

    def expect_kw(self, v):
        if not self.kw(v):
            t = self.peek()
            raise JariError(f"Expected '{v}' but found '{t[1].strip() or 'end of line'}'", t[2])
        self.p += 1

    def accept_kw(self, v):
        if self.kw(v):
            self.p += 1
            return True
        return False

    def skip_nl(self):
        while self.peek()[0] == "NL":
            self.p += 1

    def endl(self):
        t = self.peek()
        if t[0] == "NL":
            self.p += 1
        elif t[0] == "EOF" or (t[0] == "KW" and t[1] in ("end", "else", "elif", "catch")):
            pass
        else:
            raise JariError(f"Unexpected '{t[1]}'", t[2])

    def at_stmt_end(self):
        t = self.peek()
        return t[0] in ("NL", "EOF") or (t[0] == "KW" and t[1] in ("end", "else", "elif", "catch"))

    # blocks
    def program(self):
        return self.block(())

    def block(self, stops):
        out = []
        while True:
            self.skip_nl()
            t = self.peek()
            if t[0] == "EOF":
                if stops:
                    raise JariError("Missing 'end'", t[2])
                return out
            if t[0] == "KW" and t[1] in stops:
                return out
            out.append(self.stmt())

    # statements
    def stmt(self):
        t = self.peek()
        line = t[2]
        if t[0] == "KW":
            v = t[1]
            if v in ("say", "print"):
                self.p += 1
                args = []
                if not self.at_stmt_end():
                    args.append(self.expr())
                    while self.op(","):
                        self.p += 1
                        args.append(self.expr())
                self.endl()
                return ("say", line, args)
            if v in ("set", "let"):
                self.p += 1
                target = self.postfix()
                if target[0] not in ("var", "index", "member"):
                    raise JariError("Cannot assign to this", line)
                o = self.peek()
                if not (o[0] == "OP" and o[1] in ("=", "+=", "-=", "*=", "/=")):
                    raise JariError(f"Expected '=' after variable", line)
                self.p += 1
                val = self.expr()
                self.endl()
                return ("assign", line, target, o[1], val, v == "let")
            if v == "input":
                self.p += 1
                name = self.next()
                if name[0] != "ID":
                    raise JariError("input needs a variable name", line)
                prompt = None if self.at_stmt_end() else self.expr()
                self.endl()
                return ("input", line, name[1], prompt)
            if v == "if":
                return self.if_stmt()
            if v == "while":
                self.p += 1
                cond = self.expr()
                self.accept_kw("then")
                body = self.block(("end",))
                self.expect_kw("end")
                return ("while", line, cond, body)
            if v == "repeat":
                self.p += 1
                count = self.expr()
                body = self.block(("end",))
                self.expect_kw("end")
                return ("repeat", line, count, body)
            if v == "for":
                self.p += 1
                names = [self.next()[1]]
                if self.op(","):
                    self.p += 1
                    names.append(self.next()[1])
                self.expect_kw("in")
                it = self.expr()
                body = self.block(("end",))
                self.expect_kw("end")
                return ("for", line, names, it, body)
            if v == "func" and self.peek(1)[0] == "ID":
                self.p += 1
                name = self.next()[1]
                params = self.params()
                body = self.block(("end",))
                self.expect_kw("end")
                return ("funcdef", line, name, params, body)
            if v == "return":
                self.p += 1
                val = None if self.at_stmt_end() else self.expr()
                self.endl()
                return ("return", line, val)
            if v in ("break", "continue"):
                self.p += 1
                self.endl()
                return (v, line)
            if v == "use":
                return self.use_stmt()
            if v == "try":
                self.p += 1
                body = self.block(("catch", "end"))
                name = handler = None
                if self.accept_kw("catch"):
                    if self.peek()[0] == "ID":
                        name = self.next()[1]
                    handler = self.block(("end",))
                self.expect_kw("end")
                return ("try", line, body, name, handler)
            if v == "throw":
                self.p += 1
                val = self.expr()
                self.endl()
                return ("throw", line, val)
        # legacy v1 commands:  add a b result   /   sub a b result
        if (t[0] == "ID" and t[1] in ("add", "sub") and self.peek(1)[0] in ("NUM", "ID")
                and self.peek(2)[0] in ("NUM", "ID") and self.peek(3)[0] == "ID"
                and self.peek(4)[0] in ("NL", "EOF")):
            self.p += 1
            a, b = self.primary(), self.primary()
            dest = self.next()[1]
            self.endl()
            op = "+" if t[1] == "add" else "-"
            return ("assign", line, ("var", dest, line), "=", ("bin", op, a, b, line), False)
        e = self.expr()
        o = self.peek()
        if o[0] == "OP" and o[1] in ("=", "+=", "-=", "*=", "/="):
            if e[0] not in ("var", "index", "member"):
                raise JariError("Cannot assign to this", line)
            self.p += 1
            val = self.expr()
            self.endl()
            return ("assign", line, e, o[1], val, False)
        self.endl()
        return ("expr", line, e)

    def if_stmt(self):
        line = self.next()[2]
        cond = self.expr()
        self.accept_kw("then")
        clauses = [(cond, self.block(("elif", "else", "end")))]
        orelse = None
        while True:
            if self.kw("elif") or (self.kw("else") and self.peek(1)[:2] == ("KW", "if")):
                if self.kw("else"):
                    self.p += 1
                self.p += 1
                c = self.expr()
                self.accept_kw("then")
                clauses.append((c, self.block(("elif", "else", "end"))))
            elif self.kw("else"):
                self.p += 1
                orelse = self.block(("end",))
            else:
                break
        self.expect_kw("end")
        return ("if", line, clauses, orelse)

    def params(self):
        self.expect_op("(")
        params = []
        while not self.op(")"):
            name = self.next()
            if name[0] != "ID":
                raise JariError("Bad parameter name", name[2])
            default = None
            if self.op("="):
                self.p += 1
                default = self.expr()
            params.append((name[1], default))
            if self.op(","):
                self.p += 1
        self.expect_op(")")
        return params

    def use_stmt(self):
        line = self.next()[2]
        t = self.next()
        if t[0] == "STR":
            spec, is_path = t[1], True
            alias = os.path.splitext(os.path.basename(spec))[0]
        elif t[0] == "ID":
            parts = [t[1]]
            while self.op("."):
                self.p += 1
                parts.append(self.next()[1])
            spec, is_path, alias = ".".join(parts), False, parts[-1]
        else:
            raise JariError("use needs a module name or \"file path\"", line)
        if self.accept_kw("as"):
            alias = self.next()[1]
        self.endl()
        return ("use", line, spec, is_path, alias)

    # expressions
    def expr(self):
        return self.or_()

    def or_(self):
        l = self.and_()
        while self.kw("or"):
            self.p += 1
            l = ("or", l, self.and_())
        return l

    def and_(self):
        l = self.not_()
        while self.kw("and"):
            self.p += 1
            l = ("and", l, self.not_())
        return l

    def not_(self):
        if self.kw("not"):
            line = self.next()[2]
            return ("un", "not", self.not_(), line)
        return self.cmp()

    def cmp(self):
        l = self.add()
        while True:
            t = self.peek()
            if t[0] == "OP" and t[1] in ("==", "!=", "<", ">", "<=", ">="):
                self.p += 1
                l = ("bin", t[1], l, self.add(), t[2])
            elif t[0] == "KW" and t[1] == "in":
                self.p += 1
                l = ("bin", "in", l, self.add(), t[2])
            else:
                return l

    def add(self):
        l = self.mul()
        while self.peek()[0] == "OP" and self.peek()[1] in ("+", "-"):
            t = self.next()
            l = ("bin", t[1], l, self.mul(), t[2])
        return l

    def mul(self):
        l = self.unary()
        while self.peek()[0] == "OP" and self.peek()[1] in ("*", "/", "//", "%"):
            t = self.next()
            l = ("bin", t[1], l, self.unary(), t[2])
        return l

    def unary(self):
        if self.peek()[0] == "OP" and self.peek()[1] in ("-", "+"):
            t = self.next()
            return ("un", t[1], self.unary(), t[2])
        return self.power()

    def power(self):
        base = self.postfix()
        if self.op("**"):
            t = self.next()
            return ("bin", "**", base, self.unary(), t[2])
        return base

    def postfix(self):
        e = self.primary()
        while True:
            t = self.peek()
            if t[0] == "OP" and t[1] == "(":
                self.p += 1
                args = []
                while not self.op(")"):
                    args.append(self.expr())
                    if self.op(","):
                        self.p += 1
                    elif not self.op(")"):
                        raise JariError("Expected ',' or ')' in call", self.peek()[2])
                self.p += 1
                e = ("call", e, args, t[2])
            elif t[0] == "OP" and t[1] == "[":
                self.p += 1
                i = self.expr()
                self.expect_op("]")
                e = ("index", e, i, t[2])
            elif t[0] == "OP" and t[1] == ".":
                self.p += 1
                name = self.next()
                if name[0] not in ("ID", "KW"):
                    raise JariError("Expected a name after '.'", name[2])
                e = ("member", e, name[1], t[2])
            else:
                return e

    def primary(self):
        t = self.next()
        k, v, line = t
        if k == "NUM":
            return ("lit", v)
        if k == "STR":
            return self.interp(v, line)
        if k == "ID":
            return ("var", v, line)
        if k == "KW":
            if v == "true":
                return ("lit", True)
            if v == "false":
                return ("lit", False)
            if v == "null":
                return ("lit", None)
            if v == "func":
                params = self.params()
                body = self.block(("end",))
                self.expect_kw("end")
                return ("func", params, body)
        if k == "OP":
            if v == "(":
                e = self.expr()
                self.expect_op(")")
                return e
            if v == "[":
                items = []
                while not self.op("]"):
                    items.append(self.expr())
                    if self.op(","):
                        self.p += 1
                    elif not self.op("]"):
                        raise JariError("Expected ',' or ']' in list", self.peek()[2])
                self.p += 1
                return ("list", items)
            if v == "{":
                pairs = []
                while not self.op("}"):
                    key = self.expr()
                    self.expect_op(":")
                    pairs.append((key, self.expr()))
                    if self.op(","):
                        self.p += 1
                    elif not self.op("}"):
                        raise JariError("Expected ',' or '}' in dict", self.peek()[2])
                self.p += 1
                return ("dict", pairs)
        raise JariError(f"Unexpected '{v.strip() if isinstance(v, str) else v}'" if v != "\n"
                        else "Unexpected end of line", line)

    def interp(self, raw, line):
        if "{" not in raw:
            return ("lit", raw.replace("\x00", "{"))
        parts, buf, i = [], "", 0
        while i < len(raw):
            c = raw[i]
            if c == "{":
                d, j = 1, i + 1
                while j < len(raw) and d:
                    d += (raw[j] == "{") - (raw[j] == "}")
                    j += 1
                if d:
                    raise JariError("Unclosed '{' in string", line)
                if buf:
                    parts.append(buf.replace("\x00", "{"))
                    buf = ""
                toks = [(a, b, line) for a, b, _ in tokenize(raw[i + 1:j - 1])]
                parts.append(Parser(toks).expr())
                i = j
            else:
                buf += c
                i += 1
        if buf:
            parts.append(buf.replace("\x00", "{"))
        return ("interp", parts)


# ───────────────────────── values & helpers ─────────────────────────
class Module:
    def __init__(self, name, exports):
        self.name, self.exports = name, exports


def typename(v):
    if isinstance(v, bool): return "bool"
    if isinstance(v, (int, float)): return "number"
    if isinstance(v, str): return "string"
    if isinstance(v, list): return "list"
    if isinstance(v, dict): return "dict"
    if v is None: return "null"
    if isinstance(v, Module): return "module"
    return "function"


def fmt_num(x):
    if isinstance(x, float):
        if x != x: return "nan"
        if x in (float("inf"), float("-inf")): return "inf" if x > 0 else "-inf"
        if x.is_integer() and abs(x) < 1e15: return str(int(x))
        return f"{x:.12g}"
    return str(x)


def show(v, top=True):
    if v is None: return "null"
    if v is True: return "true"
    if v is False: return "false"
    if isinstance(v, str): return v if top else '"' + v.replace('"', '\\"') + '"'
    if isinstance(v, (int, float)): return fmt_num(v)
    if isinstance(v, list): return "[" + ", ".join(show(x, False) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{show(k, False)}: {show(x, False)}" for k, x in v.items()) + "}"
    if isinstance(v, Module): return f"<module {v.name}>"
    if isinstance(v, JariFunction): return f"<func {v.name}>"
    return "<builtin function>"


stringify = show


def binop(op, a, b, line):
    try:
        if op == "+":
            if isinstance(a, str) or isinstance(b, str):
                return show(a) + show(b)
            return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        if op == "/":
            if b == 0: raise JariError("Division by zero", line)
            if isinstance(a, int) and isinstance(b, int) and a % b == 0: return a // b
            return a / b
        if op == "//":
            if b == 0: raise JariError("Division by zero", line)
            return a // b
        if op == "%":
            if b == 0: raise JariError("Modulo by zero", line)
            return a % b
        if op == "**": return a ** b
        if op == "==": return a == b
        if op == "!=": return a != b
        if op == "<": return a < b
        if op == ">": return a > b
        if op == "<=": return a <= b
        if op == ">=": return a >= b
        if op == "in":
            if isinstance(b, (list, dict, str)): return a in b
            raise JariError(f"Cannot use 'in' with {typename(b)}", line)
    except JariError:
        raise
    except (TypeError, OverflowError, ValueError):
        raise JariError(f"Cannot use '{op}' on {typename(a)} and {typename(b)}", line)
    raise JariError(f"Unknown operator {op}", line)


def to_index(i, line):
    if isinstance(i, bool) or not isinstance(i, (int, float)) or int(i) != i:
        raise JariError("Index must be a whole number", line)
    return int(i)


def getindex(o, i, line):
    if isinstance(o, (list, str)):
        i = to_index(i, line)
        if -len(o) <= i < len(o): return o[i]
        raise JariError(f"Index {i} out of range (length {len(o)})", line)
    if isinstance(o, dict):
        try:
            if i in o: return o[i]
        except TypeError:
            raise JariError("Dict keys must be numbers, strings or bools", line)
        raise JariError(f"Key {show(i, False)} not found", line)
    raise JariError(f"Cannot index a {typename(o)}", line)


def setindex(o, i, v, line):
    if isinstance(o, list):
        i = to_index(i, line)
        if -len(o) <= i < len(o):
            o[i] = v
            return
        raise JariError(f"Index {i} out of range (length {len(o)})", line)
    if isinstance(o, dict):
        try:
            o[i] = v
        except TypeError:
            raise JariError("Dict keys must be numbers, strings or bools", line)
        return
    raise JariError(f"Cannot assign by index on a {typename(o)}", line)


# ───────────────────────── methods on built-in types ─────────────────────────
def _pop(l, i=-1):
    if not l: raise ValueError("pop from empty list")
    return l.pop(int(i))


def _lremove(l, x):
    if x not in l: raise ValueError(f"{show(x, False)} is not in the list")
    l.remove(x)


def _lsort(l):
    try: l.sort()
    except TypeError: raise ValueError("Cannot sort a list of mixed types")
    return l


def _lindex(l, x):
    return l.index(x) if x in l else -1


def _slice(o, a=0, b=None):
    return o[int(a):None if b is None else int(b)]


def _push(l, x): l.append(x)
def _insert(l, i, x): l.insert(int(i), x)
def _extend(l, o): l.extend(o)
def _reverse(l): l.reverse(); return l


LIST_M = {
    "push": _push, "pop": _pop, "insert": _insert, "remove": _lremove, "sort": _lsort,
    "reverse": _reverse, "join": lambda l, sep="": sep.join(show(x) for x in l),
    "contains": lambda l, x: x in l, "index": _lindex, "slice": _slice,
    "clear": lambda l: l.clear(), "copy": lambda l: list(l), "extend": _extend,
}
STR_M = {
    "upper": str.upper, "lower": str.lower, "title": str.title, "trim": str.strip,
    "split": lambda s, sep=None: s.split(sep) if sep else s.split(),
    "replace": lambda s, a, b: s.replace(a, b), "startswith": str.startswith,
    "endswith": str.endswith, "contains": lambda s, x: x in s, "find": str.find,
    "slice": _slice, "chars": lambda s: list(s), "count": str.count,
}
DICT_M = {
    "keys": lambda d: list(d.keys()), "values": lambda d: list(d.values()),
    "items": lambda d: [[k, v] for k, v in d.items()], "has": lambda d, k: k in d,
    "get": lambda d, k, default=None: d.get(k, default),
    "remove": lambda d, k: d.pop(k, None), "clear": lambda d: d.clear(),
    "copy": lambda d: dict(d), "update": lambda d, o: d.update(o),
}


# ───────────────────────── builtin functions ─────────────────────────
def to_num(x):
    if isinstance(x, bool): return int(x)
    if isinstance(x, (int, float)): return x
    s = str(x).strip()
    try: return int(s)
    except ValueError:
        try: return float(s)
        except ValueError: raise ValueError(f"Cannot convert {show(x, False)} to a number")


def b_len(x):
    if isinstance(x, (list, str, dict)): return len(x)
    raise ValueError(f"len() does not work on a {typename(x)}")


def b_range(a, b=None, step=1):
    if b is None: a, b = 0, a
    return list(range(int(a), int(b), int(step)))


def _args(a): return list(a[0]) if len(a) == 1 and isinstance(a[0], list) else list(a)


def b_min(*a):
    v = _args(a)
    if not v: raise ValueError("min() of empty list")
    return min(v)


def b_max(*a):
    v = _args(a)
    if not v: raise ValueError("max() of empty list")
    return max(v)


def b_round(x, n=0):
    n = int(n)
    r = math.floor(x * 10 ** n + 0.5) / 10 ** n
    return int(r) if n == 0 else r


def b_sorted(l):
    try: return sorted(l)
    except TypeError: raise ValueError("Cannot sort a list of mixed types")


def b_ask(prompt=""):
    try: return input(show(prompt))
    except EOFError: return ""


def b_exit(code=0): raise ExitSig(code)


BUILTINS = {
    "len": b_len, "str": show, "num": to_num, "int": lambda x: int(to_num(x)),
    "float": lambda x: float(to_num(x)), "bool": bool, "type": typename, "range": b_range,
    "abs": abs, "min": b_min, "max": b_max, "sum": lambda l: sum(l), "round": b_round,
    "sorted": b_sorted, "reversed": lambda l: list(reversed(l)),
    "map": lambda f, l: [f(x) for x in l], "filter": lambda f, l: [x for x in l if f(x)],
    "ask": b_ask, "exit": b_exit,
}


def _fact(n): return math.factorial(int(n))


def _jparse(s):
    try: return json.loads(s)
    except json.JSONDecodeError as e: raise ValueError(f"Invalid JSON: {e}")


def _fwrite(p, t): open(p, "w", encoding="utf-8").write(show(t))
def _fappend(p, t): open(p, "a", encoding="utf-8").write(show(t))
def _fread(p): return open(p, encoding="utf-8").read()
def _flines(p): return open(p, encoding="utf-8").read().splitlines()


def _shuffle(l): random.shuffle(l); return l


def _log(x, b=None):
    return math.log(x) if b is None else math.log(x, b)


BUILTIN_MODULES = {
    "math": {"sqrt": math.sqrt, "pow": math.pow, "floor": lambda x: int(math.floor(x)),
             "ceil": lambda x: int(math.ceil(x)), "abs": abs, "sin": math.sin, "cos": math.cos,
             "tan": math.tan, "log": _log, "log10": math.log10, "factorial": _fact,
             "gcd": math.gcd, "pi": math.pi, "e": math.e},
    "random": {"int": lambda a, b: random.randint(int(a), int(b)), "float": random.random,
               "choice": random.choice, "shuffle": _shuffle, "seed": random.seed},
    "time": {"now": time.time, "sleep": time.sleep, "date": lambda: time.strftime("%Y-%m-%d"),
             "clock": lambda: time.strftime("%H:%M:%S")},
    "file": {"read": _fread, "write": _fwrite, "append": _fappend, "lines": _flines,
             "exists": os.path.exists, "delete": os.remove},
    "json": {"parse": _jparse, "stringify": lambda v: json.dumps(v)},
}


# ───────────────────────── interpreter ─────────────────────────
class Env:
    __slots__ = ("vars", "parent")

    def __init__(self, parent=None):
        self.vars, self.parent = {}, parent

    def lookup(self, name, line):
        e = self
        while e:
            if name in e.vars: return e.vars[name]
            e = e.parent
        raise JariError(f"Undefined variable '{name}'", line)

    def assign(self, name, val):
        e = self
        while e:
            if name in e.vars:
                e.vars[name] = val
                return
            e = e.parent
        self.vars[name] = val


class JariFunction:
    def __init__(self, name, params, body, env, interp):
        self.name, self.params, self.body, self.env, self.interp = name, params, body, env, interp

    def __call__(self, *args):
        return self.invoke(list(args), None)

    def invoke(self, args, line):
        it = self.interp
        if len(args) > len(self.params):
            raise JariError(f"{self.name}() takes at most {len(self.params)} argument(s), got {len(args)}", line)
        local = Env(self.env)
        for i, (pname, default) in enumerate(self.params):
            if i < len(args): local.vars[pname] = args[i]
            elif default is not None: local.vars[pname] = it.ev(default, local)
            else: raise JariError(f"{self.name}() is missing argument '{pname}'", line)
        it.depth += 1
        if it.depth > 1500:
            it.depth -= 1
            raise JariError("Stack overflow: function calls nested too deeply", line)
        try:
            it.run(self.body, local)
        except ReturnSig as r:
            return r.value
        finally:
            it.depth -= 1
        return None


class Interp:
    def __init__(self, base=None, args=None):
        self.base = base or os.getcwd()
        self.builtins = Env()
        self.builtins.vars.update(BUILTINS)
        self.builtins.vars["args"] = list(args or [])
        self.glob = Env(self.builtins)
        self.modules, self.depth = {}, 0

    # running
    def run_ast(self, ast, env=None):
        try:
            self.run(ast, env or self.glob)
        except ReturnSig:
            pass
        except (BreakSig, ContinueSig):
            raise JariError("'break'/'continue' used outside a loop")

    def run_source(self, src, env=None):
        self.run_ast(Parser(tokenize(src)).program(), env)

    def run(self, stmts, env):
        for s in stmts:
            self.exec(s, env)

    def exec(self, s, env):
        try:
            self._exec(s, env)
        except JariError as e:
            if e.line is None: e.line = s[1]
            raise
        except (TypeError, ValueError, KeyError, IndexError, ZeroDivisionError,
                OverflowError, OSError) as e:
            raise JariError(str(e), s[1])
        except RecursionError:
            raise JariError("Stack overflow: recursion too deep", s[1])

    def _exec(self, s, env):
        tag = s[0]
        if tag == "say":
            print(" ".join(show(self.ev(a, env)) for a in s[2]))
        elif tag == "expr":
            self.ev(s[2], env)
        elif tag == "assign":
            _, line, target, op, valnode, declare = s
            val = self.ev(valnode, env)
            if op != "=":
                val = binop(op[0], self.ev(target, env), val, line)
            if target[0] == "var":
                (env.vars.__setitem__(target[1], val) if declare else env.assign(target[1], val))
            elif target[0] == "index":
                setindex(self.ev(target[1], env), self.ev(target[2], env), val, line)
            else:
                obj = self.ev(target[1], env)
                if not isinstance(obj, dict):
                    raise JariError(f"Cannot set '.{target[2]}' on a {typename(obj)}", line)
                obj[target[2]] = val
        elif tag == "if":
            for cond, body in s[2]:
                if self.ev(cond, env):
                    self.run(body, env)
                    return
            if s[3] is not None:
                self.run(s[3], env)
        elif tag == "while":
            while self.ev(s[2], env):
                try: self.run(s[3], env)
                except BreakSig: break
                except ContinueSig: continue
        elif tag == "repeat":
            n = self.ev(s[2], env)
            if isinstance(n, bool) or not isinstance(n, (int, float)):
                raise JariError("repeat needs a number", s[1])
            for _ in range(int(n)):
                try: self.run(s[3], env)
                except BreakSig: break
                except ContinueSig: continue
        elif tag == "for":
            names, it = s[2], self.ev(s[3], env)
            if isinstance(it, dict):
                seq = list(it.items()) if len(names) == 2 else list(it.keys())
            elif isinstance(it, (list, str)):
                seq = list(enumerate(it)) if len(names) == 2 else list(it)
            else:
                raise JariError(f"Cannot loop over a {typename(it)}", s[1])
            for item in seq:
                if len(names) == 2:
                    env.vars[names[0]], env.vars[names[1]] = item
                else:
                    env.vars[names[0]] = item
                try: self.run(s[4], env)
                except BreakSig: break
                except ContinueSig: continue
        elif tag == "funcdef":
            env.vars[s[2]] = JariFunction(s[2], s[3], s[4], env, self)
        elif tag == "return":
            raise ReturnSig(None if s[2] is None else self.ev(s[2], env))
        elif tag == "break":
            raise BreakSig()
        elif tag == "continue":
            raise ContinueSig()
        elif tag == "input":
            prompt = "> " if s[3] is None else show(self.ev(s[3], env))
            try: val = input(prompt)
            except EOFError: val = ""
            env.assign(s[2], val)
        elif tag == "use":
            env.vars[s[4]] = self.load_module(s[2], s[3], s[1])
        elif tag == "try":
            try:
                self.run(s[2], env)
            except JariError as e:
                if s[4] is not None:
                    if s[3]: env.vars[s[3]] = e.value
                    self.run(s[4], env)
        elif tag == "throw":
            v = self.ev(s[2], env)
            raise JariError(show(v), s[1], value=v)
        else:
            raise JariError(f"Unknown statement {tag}", s[1])

    # expressions
    def ev(self, n, env):
        t = n[0]
        if t == "lit": return n[1]
        if t == "var": return env.lookup(n[1], n[2])
        if t == "bin": return binop(n[1], self.ev(n[2], env), self.ev(n[3], env), n[4])
        if t == "call":
            f = self.ev(n[1], env)
            return self.call(f, [self.ev(a, env) for a in n[2]], n[3])
        if t == "interp":
            return "".join(p if isinstance(p, str) else show(self.ev(p, env)) for p in n[1])
        if t == "and":
            l = self.ev(n[1], env)
            return self.ev(n[2], env) if l else l
        if t == "or":
            l = self.ev(n[1], env)
            return l if l else self.ev(n[2], env)
        if t == "un":
            v = self.ev(n[2], env)
            if n[1] == "not": return not v
            try: return -v if n[1] == "-" else +v
            except TypeError: raise JariError(f"Cannot apply '{n[1]}' to a {typename(v)}", n[3])
        if t == "list": return [self.ev(x, env) for x in n[1]]
        if t == "dict":
            d = {}
            for k, v in n[1]:
                key = self.ev(k, env)
                try: d[key] = self.ev(v, env)
                except TypeError: raise JariError("Dict keys must be numbers, strings or bools")
            return d
        if t == "index": return getindex(self.ev(n[1], env), self.ev(n[2], env), n[3])
        if t == "member": return self.member(self.ev(n[1], env), n[2], n[3])
        if t == "func": return JariFunction("<anonymous>", n[1], n[2], env, self)
        raise JariError(f"Unknown expression {t}")

    def member(self, obj, name, line):
        if isinstance(obj, Module):
            if name in obj.exports: return obj.exports[name]
            raise JariError(f"Module '{obj.name}' has no '{name}'", line)
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if isinstance(obj, (list, str, dict)):
            if name == "length": return len(obj)
            table = LIST_M if isinstance(obj, list) else STR_M if isinstance(obj, str) else DICT_M
            if name in table: return partial(table[name], obj)
        raise JariError(f"A {typename(obj)} has no property or method '{name}'", line)

    def call(self, f, args, line):
        if isinstance(f, JariFunction):
            return f.invoke(args, line)
        if callable(f):
            try:
                return f(*args)
            except TypeError as e:
                raise JariError(f"Bad arguments in call ({e})", line)
            except (ValueError, KeyError, IndexError, ZeroDivisionError, OSError, OverflowError) as e:
                raise JariError(str(e), line)
        raise JariError(f"'{show(f, False)}' is not a function", line)

    # modules / packages / custom libraries
    def locate(self, rel):
        rel = rel.replace("\\", "/").lstrip("./") if rel.startswith("./") else rel.replace("\\", "/")
        for prefix in ("", "jari_packages/", "libs/"):
            key = prefix + rel
            if key in VFS: return ("vfs", key)
            p = os.path.join(self.base, key)
            if os.path.isfile(p): return ("file", p)
        p = os.path.join(os.path.expanduser("~"), ".jari", "packages", rel)
        if os.path.isfile(p): return ("file", p)
        return None

    def load_module(self, spec, is_path, line):
        if not is_path and spec in BUILTIN_MODULES:
            return Module(spec, dict(BUILTIN_MODULES[spec]))
        if is_path:
            cands = [spec] if spec.endswith((".jari", ".py")) else [spec + ".jari"]
        else:
            rel = spec.replace(".", "/")
            cands = [rel + ".jari", rel + "/main.jari", rel + ".py", rel + "/main.py"]
        loc = next((l for l in map(self.locate, cands) if l), None)
        if not loc:
            raise JariError(f"Cannot find module '{spec}' (looked in project folder, jari_packages/, libs/)", line)
        if loc in self.modules:
            return self.modules[loc]
        kind, key = loc
        name = os.path.splitext(os.path.basename(key))[0]
        if name == "main":
            name = os.path.basename(os.path.dirname(key)) or spec
        if key.endswith(".py"):  # native Python library
            if kind == "vfs":
                import types
                mod = types.ModuleType("jari_lib_" + name)
                exec(compile(VFS[key], key, "exec"), mod.__dict__)
            else:
                pspec = importlib.util.spec_from_file_location("jari_lib_" + name, key)
                mod = importlib.util.module_from_spec(pspec)
                pspec.loader.exec_module(mod)
            exports = getattr(mod, "exports", None) or getattr(mod, "JARI_EXPORTS", None)
            if exports is None:
                exports = {k: v for k, v in vars(mod).items()
                           if not k.startswith("_") and (callable(v) or isinstance(v, (int, float, str, list, dict)))
                           and not isinstance(v, type(os))}
            m = Module(name, dict(exports))
            self.modules[loc] = m
            return m
        src = VFS[key] if kind == "vfs" else open(key, encoding="utf-8").read()
        env = Env(self.builtins)
        m = Module(name, env.vars)  # live view of the module's globals
        self.modules[loc] = m  # register first (allows circular use)
        try:
            self.run_ast(Parser(tokenize(src)).program(), env)
        except JariError as e:
            if e.file is None: e.file = key
            raise
        m.exports = {k: v for k, v in env.vars.items() if not k.startswith("_")}
        return m


# ───────────────────────── compiler / builder / installer ─────────────────────────
def compile_file(path, out=None):
    src = open(path, encoding="utf-8").read()
    ast = Parser(tokenize(src)).program()
    out = out or os.path.splitext(path)[0] + ".jarc"
    with open(out, "wb") as f:
        f.write(MAGIC + zlib.compress(pickle.dumps({"version": VERSION, "ast": ast})))
    print(f"Compiled {path} -> {out}")
    return out


def load_compiled(path):
    data = open(path, "rb").read()
    if not data.startswith(MAGIC):
        raise JariError(f"{path} is not a JARI compiled file")
    return pickle.loads(zlib.decompress(data[len(MAGIC):]))["ast"]


def build_standalone(path, name=None):
    path = os.path.abspath(path)
    base = os.path.dirname(path)
    name = name or os.path.splitext(os.path.basename(path))[0]
    Parser(tokenize(open(path, encoding="utf-8").read())).program()  # syntax check first
    files = {}
    for root, dirs, fs in os.walk(base):
        dirs[:] = [d for d in dirs if d not in ("build", "dist", "__pycache__", ".git", "node_modules")]
        for f in fs:
            rel_root = os.path.relpath(root, base).replace("\\", "/")
            is_lib = f.endswith(".py") and ("libs" in rel_root.split("/") or "jari_packages" in rel_root.split("/"))
            if f.endswith(".jari") or is_lib:
                full = os.path.join(root, f)
                files[os.path.relpath(full, base).replace("\\", "/")] = open(full, encoding="utf-8").read()
    main_rel = os.path.relpath(path, base).replace("\\", "/")
    entry = (f"import sys\nimport jari\njari.VFS.update({files!r})\n"
             f"sys.exit(jari.run_embedded({main_rel!r}, sys.argv[1:]))\n")
    work, dist = os.path.join(base, "build"), os.path.join(base, "dist")
    os.makedirs(work, exist_ok=True)
    os.makedirs(dist, exist_ok=True)
    me = os.path.abspath(__file__)
    # 1) portable .pyz (needs Python on the target machine, nothing else)
    import zipapp
    src_dir = os.path.join(work, "pyz_src")
    shutil.rmtree(src_dir, ignore_errors=True)
    os.makedirs(src_dir)
    shutil.copy(me, os.path.join(src_dir, "jari.py"))
    open(os.path.join(src_dir, "__main__.py"), "w").write(entry)
    pyz = os.path.join(dist, name + ".pyz")
    zipapp.create_archive(src_dir, pyz, interpreter="/usr/bin/env python3")
    print(f"Built portable app: {pyz}   (run: python {name}.pyz)")
    # 2) true standalone executable via PyInstaller (no Python needed on target)
    if importlib.util.find_spec("PyInstaller") is None:
        print("PyInstaller not installed -> skipped .exe. For a real executable run:\n"
              "    pip install pyinstaller\n    jari build " + os.path.basename(path))
        return pyz
    shutil.copy(me, os.path.join(work, "jari.py"))
    entry_path = os.path.join(work, name + "_entry.py")
    open(entry_path, "w").write(entry)
    cmd = [sys.executable, "-m", "PyInstaller", "--onefile", "--clean", "--name", name,
           "--distpath", dist, "--workpath", os.path.join(work, "pyi"), "--specpath", work, entry_path]
    print("Running PyInstaller (this takes a minute)...")
    r = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
    if r.returncode == 0:
        print(f"Built standalone executable in {dist}")
    else:
        print("PyInstaller failed:\n" + r.stderr[-1500:])
    return pyz


def install_package(src, global_=False):
    dest = (os.path.join(os.path.expanduser("~"), ".jari", "packages") if global_
            else os.path.join(os.getcwd(), "jari_packages"))
    os.makedirs(dest, exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, os.path.join(dest, os.path.basename(os.path.normpath(src))), dirs_exist_ok=True)
    elif os.path.isfile(src):
        shutil.copy(src, dest)
    else:
        print(f"Not found: {src}")
        return 1
    print(f"Installed {src} -> {dest}\nUse it with:  use {os.path.splitext(os.path.basename(os.path.normpath(src)))[0]}")
    return 0


# ───────────────────────── CLI ─────────────────────────
HELP = __doc__


def report(e):
    where = f" in {e.file}" if e.file else ""
    ln = f" line {e.line}" if e.line else ""
    print(f"JARI ERROR{where}{ln}: {e.msg}", file=sys.stderr)


def run_file(path, args):
    it = Interp(os.path.dirname(os.path.abspath(path)), args)
    try:
        if path.endswith(".jarc"):
            it.run_ast(load_compiled(path))
        else:
            it.run_source(open(path, encoding="utf-8").read())
    except JariError as e:
        report(e)
        return 1
    except ExitSig as e:
        return e.code
    except FileNotFoundError:
        print(f"JARI ERROR: file not found: {path}", file=sys.stderr)
        return 1
    return 0


def run_embedded(main_rel, args):
    it = Interp(os.getcwd(), args)
    try:
        it.run_source(VFS[main_rel])
    except JariError as e:
        report(e)
        return 1
    except ExitSig as e:
        return e.code
    return 0


def repl():
    it = Interp()
    print(f"JARI Programming Language v{VERSION}\nType 'exit' to quit.")
    buf = ""
    while True:
        try:
            line = input("JARI> " if not buf else "...   ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not buf and line.strip().lower() in ("exit", "quit"):
            return 0
        buf += line + "\n"
        try:
            prog = Parser(tokenize(buf)).program()
        except JariError as e:
            if "Missing 'end'" in e.msg:
                continue
            report(e)
            buf = ""
            continue
        buf = ""
        try:
            if len(prog) == 1 and prog[0][0] == "expr":
                v = it.ev(prog[0][2], it.glob)
                if v is not None: print(show(v, False))
            else:
                it.run_ast(prog)
        except JariError as e:
            report(e)
        except ExitSig:
            return 0
        except Exception as e:
            print(f"JARI ERROR: {e}", file=sys.stderr)


def cli(argv):
    if not argv:
        return repl()
    cmd = argv[0]
    if cmd in ("-v", "--version", "version"):
        print(f"JARI {VERSION}")
        return 0
    if cmd in ("-h", "--help", "help"):
        print(HELP)
        return 0
    try:
        if cmd == "compile" and len(argv) > 1:
            out = argv[argv.index("-o") + 1] if "-o" in argv else None
            compile_file(argv[1], out)
            return 0
        if cmd == "build" and len(argv) > 1:
            build_standalone(argv[1], argv[argv.index("-o") + 1] if "-o" in argv else None)
            return 0
        if cmd == "install" and len(argv) > 1:
            return install_package(argv[1], "--global" in argv)
    except JariError as e:
        report(e)
        return 1
    if cmd == "run" and len(argv) > 1:
        argv = argv[1:]
    return run_file(argv[0], argv[1:])


def with_big_stack(fn, *a):
    sys.setrecursionlimit(60000)
    result = [0]
    try:
        threading.stack_size(128 * 1024 * 1024)
    except (ValueError, RuntimeError):
        pass

    def worker():
        try:
            result[0] = fn(*a)
        except ExitSig as e:
            result[0] = e.code

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    return result[0]


_orig_run_embedded = run_embedded


def run_embedded(main_rel, args):  # noqa: F811  (runs inside the big-stack thread)
    return with_big_stack(_orig_run_embedded, main_rel, args)


if __name__ == "__main__":
    sys.exit(with_big_stack(cli, sys.argv[1:]))
