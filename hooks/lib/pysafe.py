"""Prove a small Python script touches only free files. Python 3 stdlib only.

`safe(source, free_path)` is True only when an `ast` walk shows that the script

  * imports only sys, os, os.path, re, json, pathlib, datetime (no aliases, no
    star imports; `from` imports limited to a few inert names),
  * never calls or names exec, eval, compile, __import__, getattr, ... and
    never uses an attribute that starts with `_` or that removes, renames,
    spawns or executes (system, popen, remove, unlink, exec*, spawn*, ...),
  * uses `os`, `sys`, `json`, `re`, `pathlib` and `datetime` only through an
    allowlist of attributes (`os.path.*`, `sys.argv`, `json.loads`, ...),
  * defines no function, class or lambda,
  * passes every `open()` and every Path method that touches a file a path
    that resolves statically (string literals, single-assignment constants,
    f-strings and `+` of those, `os.path.expanduser/join/...`,
    `Path(...)`, `Path.home()`, `/`, `.expanduser()`) to an absolute path for
    which `free_path` is true.

`sys.argv[n]`, relative paths and anything else it can't resolve make it
unsafe. Fail closed: a parse error or any doubt is False. This is a
delegation nudge for the director guard, not a sandbox.
"""

import ast
import os

HOME = os.path.expanduser("~")

IMPORTS = {"sys", "os", "re", "json", "pathlib", "datetime"}
FROM_IMPORTS = {
    "pathlib": {"Path"},
    "datetime": {"datetime", "date", "timedelta", "timezone"},
    "json": {"load", "loads", "dump", "dumps"},
    "re": {"sub", "subn", "search", "match", "fullmatch", "findall", "finditer", "split",
           "escape", "I", "IGNORECASE", "M", "MULTILINE", "S", "DOTALL", "X", "VERBOSE"},
}
MODULE_ATTRS = {
    "os": {"path", "sep", "linesep"},
    "sys": {"argv", "stdout", "stderr", "stdin", "exit"},
    "json": {"load", "loads", "dump", "dumps", "JSONDecodeError"},
    "re": {"sub", "subn", "search", "match", "fullmatch", "findall", "finditer", "split",
           "escape", "I", "IGNORECASE", "M", "MULTILINE", "S", "DOTALL", "X", "VERBOSE",
           "Pattern", "error"},
    "datetime": {"datetime", "date", "time", "timedelta", "timezone"},
    "pathlib": {"Path"},
}
OS_PATH_ATTRS = {
    "exists", "isfile", "isdir", "islink", "join", "expanduser", "dirname", "basename",
    "abspath", "realpath", "normpath", "splitext", "split", "getsize", "getmtime", "relpath",
    "sep",
}
BUILTINS = {
    "print", "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "sorted",
    "reversed", "enumerate", "zip", "range", "min", "max", "sum", "any", "all", "repr",
    "isinstance", "abs", "round", "bytes", "map", "filter", "next", "iter", "format", "ord",
    "chr", "Exception", "ValueError", "KeyError", "IndexError", "OSError", "FileNotFoundError",
    "TypeError", "SystemExit", "StopIteration", "UnicodeDecodeError", "True", "False", "None",
}
# Never allowed as an attribute, on any object.
ATTR_BAN = {
    "system", "popen", "remove", "removedirs", "unlink", "rmdir", "rmtree", "rename",
    "renames", "fork", "forkpty", "kill", "killpg", "chdir", "chroot", "chmod", "chown",
    "symlink", "link", "symlink_to", "hardlink_to", "link_to", "mkfifo", "mknod", "startfile",
    "compile", "walk", "lchmod", "lchown", "truncate_dir",
}
ATTR_BAN_PREFIX = ("exec", "spawn", "_")
# Path methods: resolved base required, and the path must be free.
PATH_IO = {"read_text", "write_text", "read_bytes", "write_bytes", "open", "exists", "is_file",
           "is_dir", "mkdir", "touch", "stat"}
# Path methods that only compute a path.
PATH_PURE = {"expanduser", "resolve", "joinpath"}
# Path-ish method names that, on a base we can't resolve, make the script unsafe.
PATH_UNSAFE_ON_UNKNOWN = PATH_IO | PATH_PURE | {
    "iterdir", "glob", "rglob", "samefile", "readlink", "absolute", "cwd", "home", "lstat",
    "is_symlink", "is_mount", "owner", "group", "replace_path", "with_name", "with_suffix",
    "with_stem", "relative_to",
}
SAFE_NODES_BLOCKED = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.Global, ast.Nonlocal,
    ast.Await, ast.Yield, ast.YieldFrom, ast.AsyncFor, ast.AsyncWith,
    ast.Match,  # `case p:` binds a name that the single-assignment check would miss
)


class _Unsafe(Exception):
    pass


def _fail(why):
    raise _Unsafe(why)


class _Str(str):
    pass


class _Path(str):
    """A statically resolved path (absolute string)."""


class Checker(ast.NodeVisitor):
    def __init__(self, tree, free_path):
        self.free_path = free_path
        self.parent = {}
        for node in ast.walk(tree):
            for ch in ast.iter_child_nodes(node):
                self.parent[ch] = node
        self.modules = set()   # names bound by `import X`
        self.inert = set()     # names bound by `from X import y`
        self.has_path = False  # `from pathlib import Path`
        self.stores = {}       # name -> number of bindings
        self.tree = tree

    # -- setup
    def collect(self):
        for node in ast.walk(self.tree):
            if isinstance(node, SAFE_NODES_BLOCKED):
                _fail("construct %s" % type(node).__name__)
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.asname or (a.name not in IMPORTS and a.name != "os.path"):
                        _fail("import %s" % a.name)
                    root = a.name.split(".")[0]
                    if root in self.modules | self.inert:
                        _fail("rebound import")
                    self.modules.add(root)
            elif isinstance(node, ast.ImportFrom):
                allowed = FROM_IMPORTS.get(node.module or "")
                if node.level or allowed is None:
                    _fail("from import")
                for a in node.names:
                    if a.asname or a.name not in allowed:
                        _fail("from import name %s" % a.name)
                    if a.name in self.modules | self.inert:
                        _fail("rebound import")
                    self.inert.add(a.name)
                    if a.name == "Path":
                        self.has_path = True
        self.assigned = {}
        for node in ast.walk(self.tree):
            names = []
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                names.append(node.id)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                names.append(node.name)
            for n in names:
                if n in BUILTINS or n in self.modules or n in self.inert or n in ("open", "Path") \
                        or n.startswith("_"):
                    _fail("rebinding %s" % n)
                self.stores[n] = self.stores.get(n, 0) + 1
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                self.assigned[node.targets[0].id] = node.value

    def const(self, name):
        if self.stores.get(name) == 1:
            return self.assigned.get(name)
        return None

    # -- static evaluation: _Str / _Path / None
    def ev(self, n, depth=0):
        if depth > 20:
            return None
        d = depth + 1
        if isinstance(n, ast.Constant):
            return _Str(n.value) if isinstance(n.value, str) else None
        if isinstance(n, ast.Name):
            v = self.const(n.id)
            return self.ev(v, d) if v is not None else None
        if isinstance(n, ast.JoinedStr):
            out = ""
            for p in n.values:
                if isinstance(p, ast.Constant):
                    out += p.value
                elif isinstance(p, ast.FormattedValue) and p.format_spec is None and p.conversion == -1:
                    v = self.ev(p.value, d)
                    if not isinstance(v, str):
                        return None
                    out += str(v)
                else:
                    return None
            return _Str(out)
        if isinstance(n, ast.BinOp):
            a, b = self.ev(n.left, d), self.ev(n.right, d)
            if a is None or b is None:
                return None
            if isinstance(n.op, ast.Add) and type(a) is _Str and type(b) is _Str:
                return _Str(a + b)
            if isinstance(n.op, ast.Div) and isinstance(a, _Path) and type(b) is _Str:
                return _Path(os.path.join(a, b))
            return None
        if isinstance(n, ast.Call):
            return self.ev_call(n, d)
        if isinstance(n, ast.Attribute) and n.attr == "parent":
            b = self.ev(n.value, d)
            return _Path(os.path.dirname(b)) if isinstance(b, _Path) else None
        return None

    def ev_call(self, n, d):
        f = n.func
        args = [self.ev(a, d) for a in n.args]
        if n.keywords or any(a is None for a in args):
            return None
        if isinstance(f, ast.Name) and f.id == "Path" and self.has_path:
            return self.mkpath(args)
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and f.value.id == "pathlib" and f.attr == "Path":
                return self.mkpath(args)
            if isinstance(f.value, ast.Name) and f.value.id == "Path" and f.attr == "home" and not args:
                return _Path(HOME)
            if (isinstance(f.value, ast.Attribute) and isinstance(f.value.value, ast.Name)
                    and f.value.value.id == "pathlib" and f.value.attr == "Path"
                    and f.attr == "home" and not args):
                return _Path(HOME)
            base = self.ev(f.value, d)
            if isinstance(base, _Path):
                if f.attr == "expanduser" and not args:
                    return _Path(os.path.expanduser(base))
                if f.attr == "resolve" and not args:
                    return _Path(os.path.realpath(base))
                if f.attr == "joinpath" and all(type(a) is _Str for a in args):
                    return _Path(os.path.join(base, *args))
            if (isinstance(f.value, ast.Attribute) and f.value.attr == "path"
                    and isinstance(f.value.value, ast.Name) and f.value.value.id == "os"
                    and all(type(a) is _Str for a in args)):
                if f.attr == "expanduser" and len(args) == 1:
                    return _Str(os.path.expanduser(args[0]))
                if f.attr == "join" and args:
                    return _Str(os.path.join(*args))
                if f.attr in ("dirname", "normpath", "abspath", "realpath") and len(args) == 1:
                    return _Str(getattr(os.path, f.attr)(args[0]))
        return None

    def mkpath(self, args):
        if not args or any(type(a) is not _Str for a in args):
            return None
        p = os.path.join(*args)
        # `~` stays literal until .expanduser(); need_free() rejects it
        return _Path(p) if p.startswith(("/", "~")) else None

    def need_free(self, value, what):
        if not isinstance(value, str) or not value.startswith("/") or not self.free_path(str(value)):
            _fail("%s: path not provably free" % what)

    # -- checks
    def run(self):
        self.collect()
        for node in ast.walk(self.tree):
            self.check(node)

    def check(self, node):
        if isinstance(node, ast.Name):
            self.check_name(node)
        elif isinstance(node, ast.Attribute):
            a = node.attr
            if a in ATTR_BAN or a.startswith(ATTR_BAN_PREFIX):
                _fail("attribute %s" % a)
            # a bound method (`w = p.write_text; w('x')`, `map(p.write_text, ...)`)
            # would dodge the per-call path check: only a direct call is checked
            if a in PATH_UNSAFE_ON_UNKNOWN or a == "replace" or a.startswith(("read_", "write_")):
                par = self.parent.get(node)
                if not (isinstance(par, ast.Call) and par.func is node):
                    _fail("method %s used as a value" % a)
        elif isinstance(node, ast.Call):
            self.check_call(node)

    def check_name(self, n):
        if isinstance(n.ctx, ast.Store) or isinstance(n.ctx, ast.Del):
            return
        i = n.id
        par = self.parent.get(n)
        in_call = isinstance(par, ast.Call) and par.func is n
        if i.startswith("_"):
            _fail("name %s" % i)
        if i in self.modules:
            self.check_module_use(n)
        elif i == "open":
            if not in_call:
                _fail("open used as a value")
        elif i == "Path" and "Path" in self.inert:
            ok = in_call or (isinstance(par, ast.Attribute) and par.value is n and par.attr == "home")
            if not ok:
                _fail("Path used as a value")
        elif i in self.inert or i in BUILTINS or i in self.stores:
            pass
        else:
            _fail("unknown name %s" % i)

    def check_module_use(self, n):
        par = self.parent.get(n)
        if not (isinstance(par, ast.Attribute) and par.value is n):
            _fail("module %s used as a value" % n.id)
        if par.attr not in MODULE_ATTRS[n.id]:
            _fail("%s.%s" % (n.id, par.attr))
        if n.id == "pathlib" and not self.module_path_call(par):
            _fail("pathlib.Path used as a value")
        if n.id == "os" and par.attr == "path":
            g = self.parent.get(par)
            if not (isinstance(g, ast.Attribute) and g.value is par and g.attr in OS_PATH_ATTRS):
                _fail("os.path used as a value or unlisted attribute")

    def module_path_call(self, attr):
        g = self.parent.get(attr)
        if isinstance(g, ast.Call) and g.func is attr:
            return True
        return isinstance(g, ast.Attribute) and g.value is attr and g.attr == "home"

    def check_call(self, c):
        f = c.func
        if isinstance(f, ast.Name):
            if f.id == "open":
                self.check_open(c)
            elif f.id == "Path" and "Path" in self.inert:
                if self.ev(c) is None:
                    _fail("Path(...) does not resolve")
            elif f.id in self.stores and f.id not in BUILTINS:
                pass  # a variable holding data; no def/lambda/Path/open can reach it
            elif f.id not in BUILTINS and f.id not in self.inert:
                _fail("call to %s" % f.id)
            return
        if not isinstance(f, ast.Attribute):
            _fail("call of a computed value")
        a = f.attr
        if isinstance(f.value, ast.Name) and f.value.id == "pathlib" and a == "Path":
            if self.ev(c) is None:
                _fail("pathlib.Path(...) does not resolve")
            return
        if a == "replace" and len(c.args) < 2:
            _fail("replace with %d args (Path.replace renames)" % len(c.args))
        if a == "home":
            if self.ev(c) is None:
                _fail("home() on an unknown base")
            return
        if a in PATH_UNSAFE_ON_UNKNOWN and a != "replace" and not self.is_module_call(f):
            base = self.ev(f.value)
            if isinstance(base, _Path):
                if a in PATH_IO:
                    self.need_free(base, "Path.%s" % a)
                elif a not in PATH_PURE:
                    _fail("Path.%s" % a)
            else:
                _fail("%s on an unresolved base" % a)

    def is_module_call(self, f):
        """`os.path.exists(...)`, `re.match(...)`: a module function, not a Path method."""
        v = f.value
        while isinstance(v, ast.Attribute):
            v = v.value
        return isinstance(v, ast.Name) and v.id in self.modules and v.id != "pathlib"

    def check_open(self, c):
        target = None
        if c.args:
            target = c.args[0]
        else:
            for k in c.keywords:
                if k.arg == "file":
                    target = k.value
        if target is None:
            _fail("open without a path")
        v = self.ev(target)
        self.need_free(v, "open")


def safe(source, free_path):
    """True when `source` is provably limited to free files (see module doc)."""
    try:
        tree = ast.parse(source)
        Checker(tree, free_path).run()
        return True
    except _Unsafe:
        return False
    except Exception:  # SyntaxError, RecursionError, ValueError (null bytes), ...
        return False
