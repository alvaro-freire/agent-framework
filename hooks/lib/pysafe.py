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


# ---------------------------------------------------------------------------
# read_only(): prove a python script cannot write anything at all.
#
# Used by prod-guard: a script that provably writes nothing cannot write a
# guard file, so it may name guard paths. Fail closed: anything not on the
# allowlists below, or a parse error, is False.
# ---------------------------------------------------------------------------
import builtins as _builtins
import warnings

RO_MODULES = {"os", "json", "re", "sys", "collections", "datetime"}
RO_FROM = {
    "pathlib": {"Path"},
    "collections": {"Counter", "defaultdict", "OrderedDict"},
    "datetime": {"datetime", "date", "timedelta"},
}
RO_BLOCKED_NODES = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.Global, ast.Nonlocal,
    ast.Await, ast.Yield, ast.YieldFrom, ast.AsyncFor, ast.AsyncWith, ast.Match, ast.Starred,
)
RO_BANNED_NAMES = {
    "exec", "eval", "__import__", "getattr", "setattr", "delattr", "globals",
    "locals", "vars", "__dict__", "__builtins__", "__class__", "__getattribute__", "modules",
    "breakpoint", "input", "memoryview", "type", "super", "object", "classmethod",
    "staticmethod", "property",
    # site builtins: help('os') pulls in pydoc/pager, exit/quit raise or close stdin
    "help", "copyright", "credits", "license", "exit", "quit",
}
RO_VALUE_BUILTINS = {"True", "False", "None", "Ellipsis", "NotImplemented"}
RO_BUILTIN_CALLS = {
    "print", "len", "sorted", "list", "dict", "set", "tuple", "str", "int", "float", "bool",
    "min", "max", "sum", "any", "all", "enumerate", "zip", "range", "isinstance", "repr",
    "reversed", "map", "filter", "abs", "round", "bytes", "ord", "chr", "frozenset",
}
RO_QUAL_CALLS = {
    "os.listdir", "os.scandir", "os.stat", "os.getcwd",
    "os.path.exists", "os.path.isfile", "os.path.isdir", "os.path.join", "os.path.expanduser",
    "os.path.basename", "os.path.dirname", "os.path.getsize", "os.path.abspath",
    "os.path.realpath", "os.path.splitext",
    "json.load", "json.loads", "json.dumps",
    "re.search", "re.match", "re.fullmatch", "re.findall", "re.finditer", "re.sub", "re.compile",
    "re.split",
    "sys.stdin.read", "sys.stdin.readlines", "sys.stdin.readline",
    "collections.Counter", "collections.defaultdict", "collections.OrderedDict",
    "datetime.datetime", "datetime.date", "datetime.timedelta", "datetime.datetime.now",
    "datetime.datetime.fromtimestamp", "datetime.datetime.strptime", "datetime.date.today",
}
RO_MODULE_DATA = {
    "os.sep", "os.linesep", "os.name", "sys.argv", "sys.stdin", "sys.stdout", "sys.stderr",
    "re.I", "re.IGNORECASE", "re.M", "re.MULTILINE", "re.S", "re.DOTALL", "re.X", "re.VERBOSE",
    "json.JSONDecodeError",
}
RO_MODULE_PREFIX = {"os.path", "datetime.datetime", "datetime.date"}
RO_METHODS = {
    "read", "readline", "readlines", "read_text", "read_bytes", "exists", "is_file", "is_dir",
    "iterdir", "glob", "rglob", "stat", "startswith", "endswith", "split", "rsplit", "strip",
    "lstrip", "rstrip", "lower", "upper", "join", "format", "get", "items", "keys", "values",
    "append", "extend", "count", "index", "group", "groups", "splitlines", "encode", "decode",
    # pure helpers with no writing namesake
    "title", "partition", "rpartition", "removeprefix", "removesuffix", "isdigit", "isalpha",
    "ljust", "rjust", "zfill", "sort", "reverse", "insert", "add", "setdefault", "search",
    "match", "fullmatch", "findall", "finditer", "sub", "expanduser", "resolve", "joinpath",
    "is_absolute", "as_posix", "now", "today", "strptime", "fromtimestamp", "strftime",
    "isoformat", "total_seconds", "timestamp", "most_common", "span", "start", "end",
}
# Attributes read as data (never called): file/entry/stat/Path/match fields.
RO_DATA_ATTRS = {
    "name", "path", "parent", "stem", "suffix", "suffixes", "parts", "st_size", "st_mtime",
    "st_mode", "st_ctime", "st_atime", "st_uid", "st_gid", "st_ino", "year", "month", "day",
    "hour", "minute", "second", "days", "seconds",
}
RO_READ_MODE = {"r", "rb", "rt"}


class _RO(Exception):
    pass


def _no(why):
    raise _RO(why)


class _ReadOnly:
    def __init__(self, tree):
        self.tree = tree
        self.parent = {}
        for node in ast.walk(tree):
            for ch in ast.iter_child_nodes(node):
                self.parent[ch] = node
        self.mods = set()
        self.names = set()  # from-imported names
        self.has_path = False

    def chain(self, n):
        """('os.path.join', root_name) for a pure Name/Attribute chain, else (None, None)."""
        parts = []
        while isinstance(n, ast.Attribute):
            parts.append(n.attr)
            n = n.value
        if isinstance(n, ast.Name):
            parts.append(n.id)
            return ".".join(reversed(parts)), n.id
        return None, None

    def run(self):
        reserved = set(dir(_builtins))
        # imports only in the leading run of the module body (a docstring may come
        # first): an import after another statement, or nested in if/for/try/with,
        # runs after the interpreter state could have been changed
        leading = set()
        body = list(self.tree.body)
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            body = body[1:]
        for st in body:
            if not isinstance(st, (ast.Import, ast.ImportFrom)):
                break
            leading.add(st)
        for n in ast.walk(self.tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)) and n not in leading:
                _no("import not in the leading run")
            if isinstance(n, RO_BLOCKED_NODES):
                _no("construct %s" % type(n).__name__)
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.asname or (a.name.split(".")[0] not in RO_MODULES
                                    or ("." in a.name and a.name != "os.path")):
                        _no("import %s" % a.name)
                    self.mods.add(a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                ok = RO_FROM.get(n.module or "")
                if n.level or ok is None:
                    _no("from import")
                for a in n.names:
                    if a.asname or a.name not in ok:
                        _no("from import name")
                    self.names.add(a.name)
                    if a.name == "Path":
                        self.has_path = True
        reserved |= self.mods | self.names | {"Path", "open"}
        containers = {}
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                if n.id in reserved or n.id.startswith("__"):
                    _no("rebinding %s" % n.id)
            elif isinstance(n, ast.ExceptHandler) and n.name and (n.name in reserved or n.name.startswith("__")):
                _no("rebinding %s" % n.name)
            elif isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del)):
                _no("attribute store")
        # a subscript store is fine only into a local container
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                v = n.value
                ok = isinstance(v, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)) or (
                    isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
                    and v.func.id in ("dict", "list", "set", "defaultdict", "Counter", "OrderedDict"))
                containers.setdefault(n.targets[0].id, True)
                containers[n.targets[0].id] &= ok
            elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                par = self.parent.get(n)
                if not (isinstance(par, ast.Assign) and len(par.targets) == 1 and par.targets[0] is n):
                    containers[n.id] = False
        for n in ast.walk(self.tree):
            if isinstance(n, ast.Subscript) and isinstance(n.ctx, (ast.Store, ast.Del)):
                if not (isinstance(n.value, ast.Name) and containers.get(n.value.id)):
                    _no("subscript store")
            self.check(n)

    def check(self, n):
        if isinstance(n, ast.Name):
            self.check_name(n)
        elif isinstance(n, ast.Attribute):
            self.check_attr(n)
        elif isinstance(n, ast.Call):
            self.check_call(n)

    def check_name(self, n):
        i = n.id
        if i == "compile" or i in RO_BANNED_NAMES or i.startswith("__"):
            _no("name %s" % i)
        par = self.parent.get(n)
        if isinstance(n.ctx, ast.Load):
            if i in self.mods and not (isinstance(par, ast.Attribute) and par.value is n):
                _no("module as a value")
            callee = isinstance(par, ast.Call) and par.func is n
            if i == "open":
                if not callee:
                    _no("open as a value")
            elif i in self.mods or i in self.names or i == "Path":
                pass
            elif i in dir(_builtins):
                # a builtin (never locally rebound: rebinding is rejected) is a callee
                # in RO_BUILTIN_CALLS, or a plain value from the value allowlist
                # (`defaultdict(list)`, `key=len`, `except ValueError`); `help`,
                # `exit`... as a value would be called by a library (`re.sub('a', help, 'a')`)
                if not ((callee and i in RO_BUILTIN_CALLS) or self.builtin_value_ok(i)):
                    _no("builtin %s" % i)
            if i == "Path" and "Path" in self.names and not (
                    (isinstance(par, ast.Call) and par.func is n)
                    or (isinstance(par, ast.Attribute) and par.value is n and par.attr == "home")):
                _no("Path as a value")

    @staticmethod
    def builtin_value_ok(i):
        if i in RO_VALUE_BUILTINS or (i in RO_BUILTIN_CALLS and i not in ("map", "filter")):
            return True
        v = getattr(_builtins, i, None)
        return isinstance(v, type) and issubclass(v, BaseException)

    def check_attr(self, n):
        a = n.attr
        if a in RO_BANNED_NAMES or a.startswith("__"):
            _no("attribute %s" % a)
        par = self.parent.get(n)
        called = isinstance(par, ast.Call) and par.func is n
        if called:
            return  # check_call classifies it
        q, root = self.chain(n)
        if q is not None and root in self.mods:
            if q in RO_MODULE_DATA or q == "sys.stdin":
                return
            if isinstance(par, ast.Attribute) and par.value is n:
                return  # prefix of a longer chain, checked there
            if q in RO_MODULE_PREFIX:
                _no("module chain %s used as a value" % q)  # `pp = os.path; pp.sys...`
            _no("module attribute %s" % q)
        if isinstance(par, ast.Attribute) and par.value is n:
            # an intermediate attribute on a non-module root (`a.b.c`): only plain
            # data fields may be walked through, never `p.parser.sys.path...`,
            # `p._flavour.sys` or `q.parser.os`, which reach a module
            if a in RO_DATA_ATTRS:
                return
            _no("intermediate attribute %s" % a)
        if a in RO_DATA_ATTRS:
            return
        # a bound method (or unknown attribute) as a value
        if self.callable_arg(n):
            return
        _no("attribute value %s" % a)

    def callable_arg(self, n):
        """n is a function argument of map/filter or key=, and is an allowlisted
        direct function or method."""
        par = self.parent.get(n)
        ok_pos = (isinstance(par, ast.Call) and isinstance(par.func, ast.Name)
                  and par.func.id in ("map", "filter") and par.args and par.args[0] is n)
        ok_key = isinstance(par, ast.keyword) and par.arg == "key"
        if not (ok_pos or ok_key):
            return False
        return self.callable_ok(n)

    def callable_ok(self, f):
        if isinstance(f, ast.Name):
            return f.id in RO_BUILTIN_CALLS and f.id not in ("map", "filter")
        if isinstance(f, ast.Attribute):
            q, root = self.chain(f)
            if q is not None and root in self.mods:
                return q in RO_QUAL_CALLS
            return f.attr in RO_METHODS
        return False

    def check_call(self, c):
        f = c.func
        for k in c.keywords:
            if k.arg is None:
                _no("**kwargs")
            if k.arg == "key" and not self.callable_ok(k.value):
                _no("key= not an allowlisted function")
        if isinstance(f, ast.Name):
            if f.id == "open":
                return self.check_open(c)
            if f.id == "Path":
                if "Path" not in self.names:
                    _no("Path not imported")
                return
            if f.id in ("Counter", "defaultdict", "OrderedDict", "datetime", "date", "timedelta"):
                if f.id in self.names:
                    return
                _no("call %s" % f.id)
            if f.id not in RO_BUILTIN_CALLS:
                _no("call %s" % f.id)
            if f.id in ("map", "filter"):
                if not c.args or not self.callable_ok(c.args[0]):
                    _no("map/filter function")
            return
        if not isinstance(f, ast.Attribute):
            _no("computed call")
        q, root = self.chain(f)
        if q is not None and root in self.mods:
            if q not in RO_QUAL_CALLS:
                _no("call %s" % q)
            return
        if q == "Path.home" and "Path" in self.names:
            return
        if f.attr not in RO_METHODS:
            _no("method %s" % f.attr)

    def check_open(self, c):
        # A handle stored in a variable or bound by `with` adds no write path once
        # the whole script is proven read-only: the mode below must be a read mode
        # and no handle method that writes (write, truncate, fileno...) is in
        # RO_METHODS, nor is any call that could act on `h.name`.
        if not c.args or any(isinstance(a, ast.Starred) for a in c.args) or len(c.args) > 2:
            _no("open arguments")
        if len(c.args) == 2:
            m = c.args[1]
            if not (isinstance(m, ast.Constant) and m.value in RO_READ_MODE):
                _no("open mode")
        for k in c.keywords:
            if k.arg in ("encoding", "errors"):
                continue
            if k.arg == "mode" and len(c.args) == 1 and isinstance(k.value, ast.Constant) \
                    and k.value.value in RO_READ_MODE:
                continue
            _no("open keyword %s" % k.arg)


def read_only(code):
    """True only when an ast walk proves the python script writes nothing: no
    file or directory writes, removals, renames, processes, dynamic code or
    rebinding of anything it calls. Fail closed: a parse error or any doubt is
    False."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # `\h` in the probed text is not our warning
            tree = ast.parse(code)
        _ReadOnly(tree).run()
        return True
    except _RO:
        return False
    except Exception:  # SyntaxError, RecursionError, ValueError (null bytes), ...
        return False
