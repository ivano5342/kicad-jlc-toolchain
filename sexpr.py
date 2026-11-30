"""Tiny s-expression reader for KiCad files (netlists, footprints, lib tables).

    from sexpr import parse, child, children, val

`parse(text)` returns nested lists of strings. Quoted and bare atoms both come back
as str, so use it for reading only, never to rewrite a file. Works in any Python
(repo venv or KiCad's).
"""


def parse(text):
    pos, n = 0, len(text)

    def read():
        nonlocal pos
        out = []
        while pos < n:
            c = text[pos]
            if c in " \t\r\n":
                pos += 1
            elif c == "(":
                pos += 1
                out.append(read())
            elif c == ")":
                pos += 1
                return out
            elif c == '"':
                pos += 1
                buf = []
                while text[pos] != '"':
                    if text[pos] == "\\":
                        pos += 1
                        buf.append({"n": "\n", "t": "\t"}.get(text[pos], text[pos]))
                    else:
                        buf.append(text[pos])
                    pos += 1
                pos += 1
                out.append("".join(buf))
            else:
                start = pos
                while pos < n and text[pos] not in " \t\r\n()":
                    pos += 1
                out.append(text[start:pos])
        return out

    return read()[0]


def child(node, key):
    """First sub-list of `node` whose head is `key`, or None."""
    return next((c for c in node if isinstance(c, list) and c and c[0] == key), None)


def children(node, key):
    return [c for c in node if isinstance(c, list) and c and c[0] == key]


def val(node, key, default=""):
    """The first atom of child `key`: val(n, "ref") for (ref "R1") gives "R1"."""
    c = child(node, key) if node else None
    return c[1] if c and len(c) > 1 and isinstance(c[1], str) else default


def block_end(text, start):
    """Index just past the ')' that closes the '(' at text[start] (string-aware)."""
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
    raise ValueError("unbalanced s-expression")
