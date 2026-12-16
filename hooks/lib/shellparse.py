"""Quote-aware shell parsing shared by the guard hooks. Python 3 stdlib only.

`walk(command)` turns one Bash tool command into the simple commands it runs,
in order, after stripping what only wraps another command:

    timeout 60 x, env A=1 x, nice -n 5 x, sudo x, nohup x, time x, command x,
    exec x, stdbuf -oL x, watch -n 2 x, xargs -n1 x   -> x  (via records them)
    bash -c '…', sh -c "…", zsh -lc …, eval …        -> the commands inside
    bash <<EOF … EOF, echo '…' | sh                   -> the commands inside
    $(…), `…`, <(…)                                   -> the commands inside,
                                                         before their parent
    k get pods                                        -> kubectl get pods

Each result is a `Simple`: argv (quotes removed, `~`, `$HOME` and variables
assigned earlier in the line expanded), its redirections, the assignments in
front of it, the commands its stdout is piped into, and how it was reached.

This is a floor for hooks, not a shell: it never runs anything, and callers
must treat what it can't follow (an unknown `$VAR`, a script file) as unknown.
"""

import functools
import os
import re

HOME = os.path.expanduser("~")

SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
INTERPRETERS = {
    "python", "python3", "python2", "node", "nodejs", "perl", "ruby", "php",
    "osascript", "deno", "bun", "Rscript", "lua",
}
ALIASES = {"k": "kubectl", "tf": "terraform"}
# wrapper -> flags of that wrapper that take a value
WRAPPERS = {
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "gtimeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string", "-P"},
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "--user", "--group"},
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--max-args",
              "--max-procs", "--delimiter", "--arg-file", "--replace"},
    "stdbuf": {"-i", "-o", "-e"},
    "ionice": {"-c", "-n", "-p"},
    "watch": {"-n", "--interval"},
    "caffeinate": {"-t", "-w"},
    "nohup": set(), "time": set(), "command": set(), "exec": set(),
    "builtin": set(), "doas": {"-u"}, "chronic": set(),
}
# A wrapper whose first positional is its own argument, not the command.
WRAPPER_POSITIONAL = {"timeout": 1, "gtimeout": 1}
KEYWORDS_LEAD = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time"}
KEYWORDS_ALONE = {"fi", "done", "}", "esac", "then", "else", "do", ";;"}
OPERATORS = ("&&", "||", "|&", ";;", ";", "|", "&")
REDIR = re.compile(r"(\d*)(>>|>\||>&|>|<<<|<<-|<<|<>|<&|<)")
ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$", re.S)
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>"}
MAX_DEPTH = 6
# #70: a trap body is checked as its own line. Budget per checked line.
TRAP_MAX_BODIES = 200
TRAP_MAX_BYTES = 64 * 1024
# Round 3: hard caps checked on the text alone, BEFORE any variable work on a
# body (finding its names, reads, late writes). Over any cap: fail closed.
# A real trap body is a cleanup line of tens to a few hundred characters that
# names a handful of variables (`rc=$?; rm -rf "$tmp" "$log"; kill $pid; exit
# $rc`: 4). The caps leave ~30x headroom over a long inline cleanup (~1 KB,
# ~10 names) and keep the worst case of the variable pass a few milliseconds.
# Round 4: sizes are UTF-8 bytes (a 17,000-character body of `€` is 51 KB).
TRAP_MAX_BODY_BYTES = 32 * 1024   # one body, as written or as filled in ($X expanded)
TRAP_MAX_BODY_NAMES = 64          # distinct $names in one body
TRAP_MAX_LINE_BYTES = 64 * 1024   # all distinct bodies of one line, nested ones included
TRAP_MAX_LINE_NAMES = 256         # distinct $names summed over those bodies
# Round 4: command caps, checked once a body is parsed. A real cleanup body
# runs 1-5 commands (`rm -f "$tmp"; kill $pid`); 32 per body is ~6x that.
TRAP_MAX_BODY_COMMANDS = 32
TRAP_MAX_LINE_COMMANDS = 128      # commands in all bodies of a line


def utf8_len(text):
    """Round 4: the size of `text` in UTF-8 bytes. A lone surrogate raises
    UnicodeEncodeError: the trap path fails closed on it (round 2)."""
    return len(text.encode("utf-8"))
# Text outside single quotes that the shell fills in when the trap is set:
# an unresolved $X, ${…}, $1, $@, $(…) or `…`. The body is then unknown.
SET_TIME_DYNAMIC = re.compile(r"\$[A-Za-z_{0-9@*(]|`")
UNRESOLVED = re.compile(r"\$[A-Za-z_{0-9@*]")
VAR_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
# A trap operand with unquoted text the shell changes: $X, ${…}, `…`, $(…),
# brace or glob expansion. What `trap` receives is then unknown (#70 round 2).
BARE_DYNAMIC = re.compile(r"[$`{}*?\[]")
# Body parts whose value is not a plain named variable: positional parameters
# ($1, $@, $*), indirect or length expansion (${!X}, ${#X}).
# Round 3: also any ${X…} other than plain ${X} (`${X:-…}`, `${X:=…}`,
# `${X[0]}`, `${X/a/b}`): its value is not the variable's.
BODY_UNKNOWABLE = re.compile(r"\$\{?[1-9@*]|\$\{[!#]|\$\{[A-Za-z_][A-Za-z0-9_]*[^A-Za-z0-9_}]")
# Variables the shell itself changes between commands: never knowable from the line.
IMPLICIT_VARS = {"_", "BASH_REMATCH", "PIPESTATUS", "BASH_COMMAND", "COPROC", "BASH_ARGV", "BASH_ARGC"}
# Round 3: where the line writes a variable as a name, in one pass over the
# text (forms the parser does not see: `((F=1))`, `((F++))`, `for F in`,
# `F[0]=`, `declare -n r=F`, `${F:=…}`). A plain word (`echo tmp`) is not a write.
# Separate patterns: one alternation is ~4x slower on long lines.
WRITE_FORMS = tuple(re.compile(p) for p in (
    r"(?<![\w$\{!#/.\-])([A-Za-z_][A-Za-z0-9_]*)(?=\[|\s*(?:[-+*/%&^|]|<<|>>)?=(?!=)|\s*(?:\+\+|--))",
    r"(?:\+\+|(?:\(|,)\s*--)\s*([A-Za-z_][A-Za-z0-9_]*)(?![\w])",
    r"(?<![=!<>])=([A-Za-z_][A-Za-z0-9_]*)(?![\w/.\-])",
    r"(?:^|(?<=[\s;&|(]))(?:for|select)\s+([A-Za-z_][A-Za-z0-9_]*)",
    r"\$\{([A-Za-z_][A-Za-z0-9_]*):?="))
# A name the line makes an array: `A=(…)`, `A+=(…)`, `A[0]=…`.
ARRAY_FORMS = re.compile(r"(?<![\w$\{!#/.\-])([A-Za-z_][A-Za-z0-9_]*)(?=\[|\+?=\()")
# Round 4: `declare -n`, `local -gn`, `typeset -rn`…: a nameref writes another variable.
NAMEREF_DECLARERS = {"declare", "typeset", "local", "readonly"}
NAMEREF_FLAG = re.compile(r"-[A-Za-z]*n[A-Za-z]*")
# Commands that assign the variables their arguments name.
ASSIGNERS = {"read", "mapfile", "readarray", "getopts", "printf", "declare", "typeset", "local",
             "export", "readonly", "unset", "let", "select", "for", "wait"}


class ParseError(ValueError):
    pass


class Word:
    __slots__ = ("value", "subs", "quoted", "live", "ansi", "bare")

    def __init__(self, value, subs, quoted, live="", ansi=False, bare=""):
        self.value = value  # quotes removed; $(…) kept as text
        self.subs = subs    # inner command strings of $(…), `…`, <(…)
        self.quoted = quoted
        self.live = live    # the text outside single quotes: a $X there expands now
        self.ansi = ansi    # holds a $'…' (ANSI-C quoting, decoded by the shell)
        self.bare = bare    # the text outside any quotes (escaped characters left out)

    def __repr__(self):
        return "Word(%r)" % self.value


class Simple:
    """One simple command after unwrapping."""

    def __init__(self):
        self.argv = []          # words, wrappers stripped
        self.assigns = {}       # NAME=value in front of it (or alone)
        self.redirects = []     # (op, fd, target); target of << is the heredoc body
        self.pipe_next = []     # Simple(s) its stdout goes into, in order
        self.piped_in = False   # its stdin comes from a pipe
        self.captured = None    # 'assign' | 'arg' when it runs inside $(…)
        self.parent = None      # the Simple whose word held this $(…)
        self.via = set()        # wrappers stripped: xargs, shell, eval, timeout, ...
        self.depth = 0
        self.text = ""          # the segment as written (for logs)
        # #70: `trap 'body' SIG`. The body is checked as its own line (see
        # trap_bodies); it is never spliced into the commands of this line.
        self.dynamic_args = set()  # argv values only known when the line runs
        self.trap_raw = {}         # argv value -> the word before $X expansion
        self.trap_empty = False    # an unquoted word expanded to nothing (dropped)
        self.trap_body = None      # the body text, $X filled in when the trap is set
        self.trap_raw_body = None  # the same body as written (its $X expand when it runs)
        self.trap_dynamic = False  # a body that cannot be known before it runs
        self.trap_vars = None      # the variables the body names, when the trap is set
        self.trap_bare_dyn = False  # an operand with unquoted $, `, braces or a glob
        self.trap_over = None      # round 3: the body is over a hard cap (why)
        self.nameref = False       # round 4: `declare -n R=F` (its argv is dropped)

    @property
    def name(self):
        return os.path.basename(self.argv[0]) if self.argv else ""

    def heredoc(self):
        for op, _fd, target in self.redirects:
            if op in ("<<", "<<-"):
                return target
        return None

    def herestring(self):
        for op, _fd, target in self.redirects:
            if op == "<<<":
                return target
        return None

    def out_targets(self):
        """Files stdout or stderr is written to: [(fd, path)]. fd 1 for &>."""
        out = []
        for op, fd, target in self.redirects:
            if op in OUTPUT_OPS:
                out.append(("1" if op.startswith("&") else (fd or "1"), target))
            elif op == ">&" and not re.fullmatch(r"\d+|-", target or ""):
                out.append((fd or "1", target))  # >&file is &>file
        return out

    def stdout_to(self):
        """Where stdout ends up: None (the terminal / caller) or a path."""
        dest = None
        for op, fd, target in self.redirects:
            fd = fd or ("1" if op != "<" else "0")
            if op in ("&>", "&>>"):
                dest = target
            elif op in (">", ">>", ">|") and fd == "1":
                dest = target
            elif op == ">&" and fd == "1":
                dest = None if target == "2" else dest
        if dest in ("/dev/stdout", "/dev/tty", "/dev/fd/1", "/dev/stderr", "/dev/fd/2"):
            return None
        return dest

    def __repr__(self):
        return "Simple(%r)" % self.argv


# ---------------------------------------------------------------- lexer


def _match_paren(s, i):
    """Index just past the `)` closing the `(` at s[i-1]. Quote-aware."""
    depth, n = 1, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ParseError("unterminated quote")
            i = j + 1
            continue
        if c == '"':
            i = _skip_dquote(s, i + 1)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ParseError("unterminated $(")


def _skip_dquote(s, i):
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == '"':
            return i + 1
        if c == "$" and s[i + 1 : i + 2] == "(":
            i = _match_paren(s, i + 2)
            continue
        i += 1
    raise ParseError("unterminated quote")


def _dquote_subs(inner):
    """Command substitutions inside a double-quoted string. An escaped \\$( or
    \\` is literal text (`--body "use \\`env -S\\` here"` runs nothing)."""
    subs, i, n = [], 0, len(inner)
    while i < n:
        c = inner[i]
        if c == "\\":
            i += 2
            continue
        if c == "$" and inner[i + 1 : i + 2] == "(":
            k = _match_paren(inner, i + 2)
            if inner[i + 2 : i + 3] != "(":  # $(( arithmetic ))
                subs.append(inner[i + 2 : k - 1])
            i = k
            continue
        if c == "`":
            j = i + 1
            while j < n and inner[j] != "`":
                j += 2 if inner[j] == "\\" else 1
            if j >= n:
                break
            subs.append(inner[i + 1 : j])
            i = j + 1
            continue
        i += 1
    return subs


def lex(s):
    """Tokens: ('w', Word) | ('op', op) | ('redir', fd, op) | ('nl',).
    Heredoc bodies are attached later by `tokens()`."""
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c == "\n":
            out.append(("nl",))
            i += 1
            continue
        if c in " \t\r":
            i += 1
            continue
        if c == "\\" and s[i + 1 : i + 2] == "\n":
            i += 2
            continue
        if c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in "()":
            if c == "(" and s[i + 1 : i + 2] == "(":  # (( arithmetic ))
                j = s.find("))", i)
                i = n if j < 0 else j + 2
                continue
            out.append(("op", c))
            i += 1
            continue
        if s.startswith("&>", i):
            rop = "&>>" if s.startswith("&>>", i) else "&>"
            out.append(("redir", "", rop))
            i += len(rop)
            continue
        op = next((o for o in OPERATORS if s.startswith(o, i)), None)
        if op:
            out.append(("op", op))
            i += len(op)
            continue
        m = REDIR.match(s, i)
        if m:
            if not (m.group(2) == "<" and s[m.end() : m.end() + 1] == "("):
                fd, rop = m.group(1), m.group(2)
                out.append(("redir", fd, rop))
                i = m.end()
                continue
        word, i = _read_word(s, i)
        out.append(("w", word))
    return out


def _read_word(s, i):
    n, buf, subs, quoted = len(s), [], [], False
    live, ansi, bare = [], False, []
    while i < n:
        c = s[i]
        if c in " \t\r\n;&|()":
            break
        if c in "<>":
            if s[i + 1 : i + 2] == "(":  # process substitution <( … )
                j = _match_paren(s, i + 2)
                subs.append(s[i + 2 : j - 1])
                buf.append(s[i:j])
                bare.append("$(")
                i = j
                continue
            break
        if c == "\\":
            if i + 1 < n:
                buf.append(s[i + 1])
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ParseError("unterminated quote")
            if s[i - 1 : i] == "$":
                ansi = True  # $'…'
            buf.append(s[i + 1 : j])
            quoted = True
            i = j + 1
            continue
        if c == '"':
            quoted = True
            j = _skip_dquote(s, i + 1)
            inner = s[i + 1 : j - 1]
            subs.extend(_dquote_subs(inner))
            buf.append(re.sub(r"\\([\"\\$`])", r"\1", inner))
            live.append(re.sub(r"\\.", "", inner))
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "(":
            j = _match_paren(s, i + 2)
            if s[i + 2 : i + 3] != "(":
                subs.append(s[i + 2 : j - 1])
            buf.append(s[i:j])
            bare.append(s[i:j])
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "{":
            j = s.find("}", i)
            if j < 0:
                raise ParseError("unterminated ${")
            buf.append(s[i : j + 1])
            live.append(s[i : j + 1])
            bare.append(s[i : j + 1])
            i = j + 1
            continue
        if c == "`":
            j = s.find("`", i + 1)
            if j < 0:
                raise ParseError("unterminated backtick")
            subs.append(s[i + 1 : j])
            buf.append(s[i : j + 1])
            bare.append("`")
            i = j + 1
            continue
        buf.append(c)
        live.append(c)
        bare.append(c)
        i += 1
    return Word("".join(buf), subs, quoted, "".join(live), ansi, "".join(bare)), i


HEREDOC_OP = re.compile(r"(?<!<)<<(-?)\s*(?!__HEREDOC)(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
_HD_COUNTER = [0]


def _in_quotes(line, pos):
    """True when `pos` is inside quotes (a `$(` inside "…" starts fresh).
    `line` may hold earlier lines too, so a quote opened on one line
    (`python3 -c "` …) still counts on the next. Comments are skipped."""
    q, stack, i = None, [], 0
    while i < pos:
        ch = line[i]
        if ch == "\\" and q != "'":
            i += 2
            continue
        if q is None and ch == "#" and (i == 0 or line[i - 1] in " \t\n;&|("):
            nl = line.find("\n", i)
            if nl < 0 or nl >= pos:
                return True  # inside a comment: not an operator
            i = nl
            continue
        if q != "'" and line.startswith("$(", i):
            stack.append(q)
            q = None
            i += 2
            continue
        if q is None and ch == ")" and stack:
            q = stack.pop()
        elif q is None and ch in "'\"":
            q = ch
        elif ch == q:
            q = None
        i += 1
    return q is not None


def cut_heredocs(command):
    """Move heredoc bodies out of the text (they are not shell), leaving a
    unique placeholder delimiter. Returns (text, {placeholder: body})."""
    lines, out, bodies, i = command.split("\n"), [], {}, 0
    while i < len(lines):
        line = lines[i]
        i += 1
        pend = []

        before = "\n".join(out) + "\n" if out else ""

        def sub(m, line=line, pend=pend, before=before):
            if _in_quotes(before + line, len(before) + m.start()):
                return m.group(0)
            _HD_COUNTER[0] += 1
            key = "__HEREDOC%d__" % _HD_COUNTER[0]
            pend.append((key, m.group(3), m.group(1) == "-"))
            return "<<" + key

        out.append(HEREDOC_OP.sub(sub, line))
        for key, delim, dash in pend:
            body = []
            while i < len(lines):
                ln = lines[i]
                i += 1
                if (ln.lstrip("\t") if dash else ln).rstrip() == delim:
                    break
                body.append(ln)
            bodies[key] = "\n".join(body)
    return "\n".join(out), bodies


# ---------------------------------------------------------------- segments


def _expand(value, vars_):
    if value.startswith("~") and (len(value) == 1 or value[1] == "/"):
        value = HOME + value[1:]

    def rep(m):
        name = m.group(1) or m.group(2)
        if name == "HOME":
            return HOME
        return vars_.get(name, m.group(0))

    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", rep, value)


def _raw_segments(toks, bodies):
    """Group tokens into simple commands: [(words, redirects, sep_after)]."""
    segs, words, redirs, last_op = [], [], [], None
    case_depth, case_pat = 0, False
    k = 0
    while k < len(toks):
        t = toks[k]
        if t[0] == "w":
            words.append(t[1])
            last_op = None
        elif t[0] == "redir":
            target = Word("", [], False)
            if k + 1 < len(toks) and toks[k + 1][0] == "w":
                target = toks[k + 1][1]
                k += 1
            if t[2] in ("<<", "<<-"):
                target = Word(bodies.get(target.value, ""), [], True)
            redirs.append((t[2], t[1], target))
            last_op = None
        else:
            if t[0] == "nl" and last_op in ("|", "|&", "&&", "||") and not words and not redirs:
                k += 1
                continue  # a line ending in a pipe or && continues
            sep = ";" if t[0] == "nl" or t[1] in ("(", ")", ";;") else t[1]
            op = t[1] if t[0] == "op" else None
            if words or redirs:
                lead = words
                while lead and lead[0].value in KEYWORDS_LEAD and not lead[0].quoted:
                    lead = lead[1:]
                first = lead[0] if lead and not lead[0].quoted else None
                drop = False
                if first is not None and first.value == "case" and any(
                        w.value == "in" and not w.quoted for w in words):
                    case_depth += 1  # the head holds the first pattern word(s)
                    case_pat = op != ")"
                elif first is not None and first.value == "esac" and len(lead) == 1:
                    case_depth, case_pat = max(0, case_depth - 1), False
                elif case_pat and op in ("|", ")") and not redirs and not any(w.subs for w in words) and lead is words:
                    # `a|b)` / `*)`: a case pattern, not a command. Only this exact
                    # shape is dropped; a pattern with `$(...)` still runs its command.
                    drop = True
                    case_pat = op != ")"
                else:
                    case_pat = False
                if not drop:
                    segs.append((words, redirs, sep))
                    if op == ";;" and case_depth > 0:
                        case_pat = True
            words, redirs = [], []
            last_op = sep if t[0] == "op" else None
        k += 1
    if words or redirs:
        segs.append((words, redirs, None))
    return segs


def walk(command, depth=0, vars_=None, bodies=None):
    """All simple commands `command` runs, in execution order (see module doc)."""
    if depth > MAX_DEPTH:
        raise ParseError("nested too deep")
    if depth == 0:
        _trap_budget_reset()
    vars_ = {} if vars_ is None else vars_
    text, new_bodies = cut_heredocs(command)
    bodies = dict(bodies or {}, **new_bodies)
    out = []
    prev = None  # previous Simple in the current pipeline
    for words, redirs, sep in _raw_segments(lex(text), bodies):
        if words and words[0].value in KEYWORDS_ALONE and len(words) == 1 and not redirs:
            prev = None
            continue
        while words and words[0].value in KEYWORDS_LEAD and not words[0].quoted:
            words = words[1:]
        if words and words[0].value in ("for", "case", "select", "function") and not words[0].quoted:
            prev = None if sep != "|" else prev
            continue
        c = Simple()
        c.depth = depth
        c.text = " ".join(w.value for w in words)[:400]
        subs = []
        # assignments in front
        i = 0
        while i < len(words) and ASSIGN.match(words[i].value) and not words[i].value.startswith("="):
            m = ASSIGN.match(words[i].value)
            val = _expand(m.group(3), vars_)
            c.assigns[m.group(1)] = val
            subs.extend((s, "assign") for s in words[i].subs)
            i += 1
        rest = words[i:]
        if rest and rest[0].value in ("export", "declare", "typeset", "local", "readonly") and all(
            ASSIGN.match(w.value) or w.value.startswith("-") for w in rest[1:]
        ) and any(ASSIGN.match(w.value) for w in rest[1:]):
            # round 4 (#70): `declare -n R=F` keeps no argv; remember the nameref
            c.nameref = rest[0].value in NAMEREF_DECLARERS and any(
                NAMEREF_FLAG.fullmatch(w.value) for w in rest[1:])
            for w in rest[1:]:
                m = ASSIGN.match(w.value)
                if m:
                    c.assigns[m.group(1)] = _expand(m.group(3), vars_)
                    subs.extend((s, "assign") for s in w.subs)
            rest = []
        for w in rest:  # `env T="$(…)" cmd`, `make T=$(…)`: still an assignment
            subs.extend((s, "assign" if ASSIGN.match(w.value) else "arg") for s in w.subs)
        c.argv = [_expand(w.value, vars_) for w in rest]
        if "trap" in c.argv:  # #70: only a trap needs this (also `$T` with T=trap)
            try:
                _classify_trap(c, rest, vars_)
            except Exception:  # round 4: part of the fail-closed trap path
                c.trap_bare_dyn = c.trap_dynamic = True
        for op, fd, target in redirs:
            if op in ("<<", "<<-"):
                c.redirects.append((op, fd, target.value))
            else:
                subs.extend((s, "arg") for s in target.subs)
                c.redirects.append((op, fd, _expand(target.value, vars_)))
        if not c.argv:
            vars_.update(c.assigns)  # `A=x;` applies to later commands
        # commands inside $(…) run first
        for sub, how in subs:
            for inner in walk(sub, depth + 1, dict(vars_), bodies):
                if inner.captured is None:
                    inner.captured = how
                    inner.parent = c
                out.append(inner)
        expanded = _unwrap(c, depth, vars_, bodies)
        if prev is not None:
            prev.pipe_next.extend(expanded[:1])
            for e in expanded[:1]:
                e.piped_in = True
            # earlier links in the same pipeline see the whole rest of it
        out.extend(expanded)
        if sep in ("|", "|&"):
            prev = expanded[-1] if expanded else None
        else:
            prev = None
    _close_pipelines(out)
    return out


def _close_pipelines(cmds):
    """Make pipe_next the full rest of the pipeline, not just the next link."""
    for c in cmds:
        chain, seen = [], set()
        nxt = list(c.pipe_next)
        while nxt and id(nxt[0]) not in seen:
            n = nxt[0]
            seen.add(id(n))
            chain.append(n)
            nxt = list(n.pipe_next[:1])
        c.pipe_next = chain


def _strip_flags(argv, takes_value, positional=0):
    """Drop leading flags (and their values) and `positional` own arguments."""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            i += 1
            break
        if a.startswith("-") and len(a) > 1:
            if a in takes_value:
                i += 2
                continue
            if any(a.startswith(f) and len(f) == 2 and len(a) > 2 for f in takes_value if not f.startswith("--")):
                i += 1  # -n5, -oL
                continue
            i += 1
            continue
        if ASSIGN.match(a) and os.path.basename(argv[0]) in ("env", "sudo"):
            i += 1
            continue
        if positional:
            positional -= 1
            i += 1
            continue
        break
    return argv[i:]


def _unwrap(c, depth, vars_, bodies):
    """Replace wrapper commands by what they run. Returns a list of Simples."""
    for _ in range(8):
        if not c.argv:
            return [c]
        name = os.path.basename(c.argv[0])
        if name in ALIASES:
            c.argv = [ALIASES[name]] + c.argv[1:]
            continue
        if name in WRAPPERS:
            if name == "env":
                for a in c.argv[1:]:
                    m = ASSIGN.match(a)
                    if m:
                        c.assigns[m.group(1)] = m.group(3)
                    elif not a.startswith("-"):
                        break
            rest = _strip_flags(c.argv, WRAPPERS[name], WRAPPER_POSITIONAL.get(name, 0))
            if name == "env" and "-S" in c.argv:
                j = c.argv.index("-S")
                return _from_script(c, " ".join(c.argv[j + 1 :]), "env-S", depth, vars_, bodies)
            if not rest:
                return [c]  # a bare `env`, `time`: the wrapper is the command
            c.via.add(name)
            c.argv = rest
            continue
        if name in SHELLS:
            script = _dash_c(c.argv)
            if script is not None:
                return _from_script(c, script, "shell", depth, vars_, bodies)
            body = c.heredoc() or c.herestring()
            if body is not None and len([a for a in c.argv[1:] if not a.startswith("-")]) == 0:
                return _from_script(c, body, "shell", depth, vars_, bodies)
            return [c]
        if name == "eval":
            return _from_script(c, " ".join(c.argv[1:]), "eval", depth, vars_, bodies)
        if name == "trap":
            # #70: record the body only. `trap` stays one ordinary command
            # (its pipe and redirects untouched); see trap_bodies().
            try:
                _set_trap(c, vars_)
            except Exception:  # round 3: any error here fails closed in trap_bodies
                c.trap_dynamic, c.trap_body = True, None
            return [c]
        return [c]
    return [c]


def _classify_trap(c, rest, vars_):
    """#70: which `trap` operands the shell changes when the trap is set
    (`$X`, `$(…)`, `$'…'`, unquoted globs or braces). Round 4: any error here
    marks the trap dynamic (walk), so the line keeps its own verdicts and the
    trap denies."""
    c.trap_bare_dyn = any(BARE_DYNAMIC.search(w.bare) for w in rest)
    for w, a in zip(rest, c.argv):
        if w.subs or w.ansi or SET_TIME_DYNAMIC.search(_expand(w.live, vars_)) \
                or c.trap_raw.setdefault(a, w.value) != w.value:
            c.dynamic_args.add(a)
        if a == "" and not w.quoted:
            c.trap_empty = True  # `X=; trap $X 'body' EXIT`: the shell drops it


def _set_trap(c, vars_):
    if c.trap_bare_dyn:
        # round 2: `trap 'cat .env'${IFS}EXIT`, `trap $X …`: fail closed
        c.trap_dynamic = True
        return
    argv = [a for a in c.argv if a != ""] if c.trap_empty else c.argv
    action = _trap_action(argv)
    if action is None:
        return
    if action in c.dynamic_args or "$'" in action:
        c.trap_dynamic = True
        return
    raw = c.trap_raw.get(action, action)
    c.trap_over = _trap_cap(raw, action)  # round 3: before any variable work
    if c.trap_over:
        return
    c.trap_body, c.trap_raw_body = action, raw
    c.trap_vars = _named_vars(raw, vars_) if raw == action else dict(
        _named_vars(raw, vars_), **_named_vars(action, vars_))


_TRAP_BUDGET = {"bytes": 0, "names": 0, "seen": set(), "over": None}


def _trap_budget_reset():
    _TRAP_BUDGET.update(bytes=0, names=0, seen=set(), over=None)


def _trap_cap(*texts):
    """Round 3: why the trap body `texts` (as written, as filled in) is over a
    hard cap, or None. Checked on sizes first, then on one cached scan of
    the names; the line's budget counts each distinct body once.
    Round 4: sizes in UTF-8 bytes; a body is marked seen only once it passed
    every cap, and once any cap fails, every later trap of the line fails too
    (the failure is remembered until the next top-level walk)."""
    if _TRAP_BUDGET["over"]:
        return _TRAP_BUDGET["over"]
    why = _trap_cap_check(texts)
    if why:
        _TRAP_BUDGET["over"] = why
    return why


def _trap_cap_check(texts):
    sizes = {}
    for t in texts:
        if len(t) > TRAP_MAX_BODY_BYTES:  # bytes >= characters: no encoding needed
            return "body over %d bytes" % TRAP_MAX_BODY_BYTES
        sizes[t] = utf8_len(t)
        if sizes[t] > TRAP_MAX_BODY_BYTES:
            return "body over %d bytes" % TRAP_MAX_BODY_BYTES
    for t in sizes:
        if t in _TRAP_BUDGET["seen"]:
            continue
        _TRAP_BUDGET["bytes"] += sizes[t]
        if _TRAP_BUDGET["bytes"] > TRAP_MAX_LINE_BYTES:
            return "trap bodies of the line over %d bytes" % TRAP_MAX_LINE_BYTES
        names = len(_body_scan(t)[0])
        if names > TRAP_MAX_BODY_NAMES:
            return "body names over %d variables" % TRAP_MAX_BODY_NAMES
        _TRAP_BUDGET["names"] += names
        if _TRAP_BUDGET["names"] > TRAP_MAX_LINE_NAMES:
            return "trap bodies of the line name over %d variables" % TRAP_MAX_LINE_NAMES
        _TRAP_BUDGET["seen"].add(t)
    return None


@functools.lru_cache(maxsize=512)
def _body_scan(text):
    """Round 3, one pass per body, cached: (the names it references, the names
    it reads before assigning them itself). Only a run of plain assignments at
    the very start of the body (`rc=$?; …`) makes a name the body's own; a
    literal word (`echo F`), a prefix assignment (`F=x cmd`), a conditional
    one (`F=x && …`) or `F+=` never does. Callers check the length caps first."""
    names = frozenset(VAR_REF.findall(text))
    if len(names) > TRAP_MAX_BODY_NAMES:
        return names, names
    try:
        toks = lex(text)
    except ParseError:
        return names, names
    owned, reads, seg = set(), set(), []

    def commit():
        for w in seg:  # `A=1 B=$A`: in order, like the shell
            m = ASSIGN.match(w.value)
            reads.update(n for n in VAR_REF.findall(w.value) if n not in owned)
            if m.group(2):  # `F+=x` reads F
                reads.add(m.group(1))
            else:
                owned.add(m.group(1))
        seg.clear()

    for t in toks:
        if t[0] == "w" and re.match(r"[A-Za-z_][A-Za-z0-9_]*\+?=", t[1].bare) and ASSIGN.match(t[1].value):
            seg.append(t[1])
            continue
        if t[0] == "nl" or t == ("op", ";"):
            commit()
            continue
        break
    else:
        commit()
    return names, frozenset((names - owned) | reads)


def _trap_action(argv):
    """The action of `trap [--] action sig…`, or None when the line sets no
    action: `trap`, `trap -p|-l|-P …`, `trap - SIG`, `trap '' SIG` (ignore),
    `trap SIG` (one operand: reset), `trap 2 3` (a number first: reset)."""
    args = argv[1:]
    if args and args[0] == "--":
        args = args[1:]
    elif args and re.fullmatch(r"-[plP]+", args[0]):
        return None  # -p, -l, -P: print. zsh has no options: `trap '-x; cmd' EXIT` runs
    if len(args) < 2:
        return None
    action = args[0]
    if action in ("", "-") or re.fullmatch(r"\d+", action):
        return None
    return action


def _named_vars(text, vars_):
    """The known variables `text` names, as they are now. Values were expanded
    when assigned, so their own $X are not followed: the cost is the size of
    the text, never of `vars_` or of a chain of variables (#70 round 2).
    Round 3: the names come from the cached scan, after the caps."""
    return {name: vars_[name] for name in _body_scan(text)[0] if name in vars_}


def _dash_c(argv):
    skip = False
    for i, a in enumerate(argv[1:], 1):
        if skip:
            skip = False
            continue
        if a in ("-o", "+o", "-O", "+O"):
            skip = True
            continue
        if a == "-c" or (re.fullmatch(r"-[a-zA-Z]+", a) and "c" in a[1:]):
            return argv[i + 1] if i + 1 < len(argv) else ""
        if not a.startswith("-") and not a.startswith("+"):
            return None
    return None


def _from_script(c, script, how, depth, vars_, bodies):
    inner = walk(script, depth + 1, dict(vars_), bodies)
    for x in inner:
        x.via |= c.via | {how}
        if x.captured is None and c.captured is not None:
            x.captured, x.parent = c.captured, c.parent
    # The wrapper's own redirects and pipe apply to the last inner command.
    if inner:
        inner[-1].redirects = inner[-1].redirects + c.redirects
    return inner or [c]


def feed_shell_from_echo(cmds, depth=0, unparsable=None):
    """`echo 'cmd' | sh` and `printf … | bash`: the echoed text as commands.
    Text that does not parse raises ParseError (fail closed), unless
    `unparsable` is a list: then a marker is appended to it and the commands
    parsed so far are kept, so the caller can fail closed on that part alone."""
    extra = []
    for c in cmds:
        if c.name in ("echo", "printf") and c.pipe_next and c.pipe_next[0].name in SHELLS:
            text = " ".join(a for a in c.argv[1:] if not (c.name == "echo" and a in ("-e", "-n")))
            try:
                for x in walk(text, depth + 1):
                    x.via.add("shell")
                    extra.append(x)
            except ParseError:
                if unparsable is None:
                    raise ParseError("unparsable text piped to a shell")  # fail closed
                unparsable.append(text)
    return extra


class _Late:
    """Which variables may change after a given trap of the line (by its index
    in the line's command list, and by where its body ends in the text). Built
    in one pass over the commands and one over the text: the cost is linear in
    the line, whatever the number of traps or of variables (#70 rounds 2-3)."""

    def __init__(self, cmds, command):
        self.counts, self.last, self.last_dynamic = {}, {}, -1
        self.moves = False  # a `cd`: PWD, OLDPWD, DIRSTACK change
        self.nameref = False
        self.arrays = set(m.group(1) for m in ARRAY_FORMS.finditer(command))
        for k, c in enumerate(cmds):
            names = set(c.assigns)
            self.nameref = self.nameref or c.nameref
            for n in c.assigns:
                self.counts[n] = self.counts.get(n, 0) + 1
            if c.argv:
                name = c.name
                if name in ("cd", "pushd", "popd"):
                    self.moves = True
                if "$" in c.argv[0] or "`" in c.argv[0] or name in ("source", ".", "eval"):
                    self.last_dynamic = k  # may assign any variable
                elif name == "printf" and any(a.startswith("-v") for a in c.argv[1:]):
                    self.last_dynamic = k  # round 4: `printf -vF`, `printf -v'F'`: any name
                elif name in NAMEREF_DECLARERS and any(NAMEREF_FLAG.fullmatch(a) for a in c.argv[1:]):
                    # Round 4: `declare -n R="F"` (also -gn, `local -n`, a target
                    # from ${arr[0]}): later writes to R write F, wherever the
                    # nameref is on the line. Any variable may change after any trap.
                    self.nameref = True
                elif name in ASSIGNERS:
                    names.update(("REPLY", "MAPFILE", "OPTARG", "OPTIND"))
                    array = name in ("mapfile", "readarray") or any(
                        re.fullmatch(r"-[A-Za-z]*[aA][A-Za-z]*", a) for a in c.argv[1:])
                    for a in c.argv[1:]:
                        if re.search(r"[$`]", a):
                            self.last_dynamic = k
                        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", a)
                        if m:
                            names.add(m.group(0))
                            if array:
                                self.arrays.add(m.group(0))
            for n in names:
                self.last[n] = k
        if self.nameref:
            self.last_dynamic = len(cmds)  # after every trap of the line
        # Round 3: where each name is last written in the text, one pass. Only
        # write forms count (WRITE_FORMS); `echo tmp` does not write tmp.
        self.pos = {}
        for form in WRITE_FORMS:
            for m in form.finditer(command):
                if m.start() > self.pos.get(m.group(1), -1):
                    self.pos[m.group(1)] = m.start()

    def last_written(self, name):
        """Where `name` is last written as a name in the text (`F=`, `F+=`,
        `((F++))`, `for F in`, `F[0]=`, `declare -n r=F`, `${F:=…}`), or -1."""
        return self.pos.get(name, -1)

    def changes(self, name, k, end):
        """True when `name` may hold another value when the trap at index `k`,
        whose body ends at `end` in the text, runs, or its value is not one
        string (an array, a variable the shell sets itself)."""
        return (self.counts.get(name, 0) > 1 or self.last.get(name, -1) > k or self.last_dynamic > k
                or (self.moves and name in ("PWD", "OLDPWD", "DIRSTACK"))
                or name in IMPLICIT_VARS or name in self.arrays
                or self.last_written(name) >= end)


def trap_bodies(cmds, command=""):
    """#70: the bodies of the `trap` commands in `cmds`, each as its OWN command
    list, never spliced into `cmds`: [(body text, commands)], plus the texts
    that cannot be checked (dynamic, unparsable, nested too deep, over the
    budget, or naming a variable whose value when the trap runs is not known).
    Traps inside a body are found the same way, recursively. Each distinct body
    is parsed once, so the cost is linear in the text.

    Round 2 (fail closed): the state of the line when the trap runs is never
    guessed. A body is judged with the variables as they are when it is set,
    and only when none of the variables it reads can change afterwards: a
    variable assigned (or named by `read`, `for`, `printf -v`, `declare`, …)
    after the trap anywhere on the line, on any path (`||`, after `exit`,
    inside `eval`), or assigned twice, makes the body unknown. So does a body
    read inside another body, or a positional or indirect expansion.

    Round 3: a body over a hard cap (TRAP_MAX_BODY_*/TRAP_MAX_LINE_*, checked
    when the trap is set, before any variable work) fails closed at once, and
    so does every other trap of the line: nothing more is analysed.

    Round 4: over TRAP_MAX_BODY_COMMANDS in one body or TRAP_MAX_LINE_COMMANDS
    in all of them, the line fails closed.

    Option (b): this is parsing only (no file, glob, stat or subprocess). The
    hooks never run their own checks on a body: see trap_findings()."""
    bodies, bad = [], []
    if not any(c.trap_dynamic or c.trap_body is not None or c.trap_over for c in cmds):
        return bodies, bad
    over = [c.trap_over for c in cmds if c.trap_over]
    if over:
        return bodies, ["trap body over the size cap: " + over[0]]
    late = _Late(cmds, command)
    index = {id(c): k for k, c in enumerate(cmds)}
    # Where each top-level body ends in the text: found in order from the end
    # of the previous one, so a wrong match is never later than the real one.
    # Not found (escaped, or built by eval): from the first `trap` of the line.
    ends, cursor, first = {}, 0, max(command.find("trap"), 0)
    for c in cmds:
        if c.trap_raw_body:
            p = command.find(c.trap_raw_body, cursor) if cursor >= 0 else -1
            if p < 0:
                ends[id(c)], cursor = first, -1  # round 3: no more searching (linear)
            else:
                cursor = ends[id(c)] = p + len(c.trap_raw_body)
    queue, seen, size, ncmds = list(cmds), set(), 0, 0
    k = 0
    while k < len(queue):
        c = queue[k]
        k += 1
        if c.trap_over:  # a nested body over a cap: stop here
            bad.append("trap body over the size cap: " + c.trap_over)
            return bodies, bad
        if c.trap_dynamic:
            bad.append(" ".join(c.argv)[:200])
            continue
        if c.trap_body is None:
            continue
        raw = c.trap_raw_body
        try:
            reads = _body_scan(raw)[1] | _body_scan(c.trap_body)[1]
            at = index.get(id(c))
            if BODY_UNKNOWABLE.search(raw) or BODY_UNKNOWABLE.search(c.trap_body) or (reads and (
                    at is None or any(late.changes(n, at, ends.get(id(c), first)) for n in reads))):
                bad.append(raw[:200])  # its value when the trap runs is not known
                continue
        except Exception:
            bad.append(raw[:200])
            continue
        # The body as filled in when the trap is set and as written, with the
        # variables of when it is set (they do not change afterwards: above).
        for text in dict.fromkeys((c.trap_body, raw)):
            key = (text, tuple(sorted(c.trap_vars.items())))
            if key in seen:
                continue  # the same body again: judged once
            seen.add(key)
            try:
                size += utf8_len(text)
                if len(seen) > TRAP_MAX_BODIES or size > TRAP_MAX_BYTES:
                    bad.append("too many or too large trap bodies")
                    return bodies, bad
                inner = walk(text, c.depth + 1, dict(c.trap_vars))
                inner = inner + feed_shell_from_echo(inner, c.depth + 1, bad)
                ncmds += len(inner)
                if len(inner) > TRAP_MAX_BODY_COMMANDS or ncmds > TRAP_MAX_LINE_COMMANDS:
                    bad.append("trap bodies: over %d commands in a body or %d on the line"
                               % (TRAP_MAX_BODY_COMMANDS, TRAP_MAX_LINE_COMMANDS))
                    return bodies, bad  # round 4: nothing more is judged
                if any(x.argv and (UNRESOLVED.search(x.argv[0]) or (
                        x.name in ("source", ".") and any(UNRESOLVED.search(a) for a in x.argv[1:])))
                        for x in inner):
                    bad.append(text[:200])  # `trap '$X' EXIT`, `eval $X`: runs an unknown command
                    continue
            except Exception:  # ParseError, RecursionError, UnicodeError…: this body fails closed
                bad.append(text[:200])
                continue
            bodies.append((text, inner))
            queue.extend(inner)
    return bodies, bad


def all_commands_isolated(command):
    """(cmds, piped_unparsable, trap_bodies, trap_unparsable): all_commands_partial
    plus the trap bodies, each a separate command list (see trap_bodies). Any
    error in the trap pass fails closed on the traps alone: the line's own
    commands are still returned."""
    cmds, bad = all_commands_partial(command)
    try:
        bodies, trap_bad = trap_bodies(cmds, command)
    except Exception:
        bodies, trap_bad = [], ["unparsable-trap"]
    return cmds, bad, bodies, trap_bad


# #70 option (b): a trap body is judged by parsing alone. Judging a body with a
# hook's own checks (a glob for secret paths, reading or stat-ing a named file,
# a git, gh or kubectl lookup) can outlast the hook's 5 s timeout, and Claude
# Code then runs the line (rounds 2-4). So a body passes only when each of its
# commands is in this static table, judged from its words alone; every other
# command (git, gh, kubectl, psql, cat, cp, curl, a relative path, a glob, a
# wrapper, a pipe, a redirect to a file...) is denied outright. The directory
# the trap runs in never matters: only absolute temp paths pass.
TRAP_VAR = r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?"
# Round b2: a body may assign only lower-case script variables (`rc=$?`), never
# IFS, PATH or any other upper-case name.
TRAP_BODY_ASSIGN = re.compile(r"[a-z_][a-z0-9_]*")
# One entry right under /tmp (`/tmp/x.$$`): no glob, no `..`, no `/` after it,
# so no path runs through a symlink the line may have made (`rm -rf /tmp/l`
# removes the link /tmp/l itself, never what it points to).
TRAP_TEMP_PATH = re.compile(r"/(?:private/)?tmp/(?!\.\.?(?:/|$))(?:[A-Za-z0-9_.+@%=,-]|\$\$)+")
# `$(mktemp)`, `$(mktemp -d)`, `$(mktemp /tmp/x.XXXX)`: a path mktemp just made,
# as the parser fills it in (`tmp=$(mktemp); trap 'rm -f "$tmp"' EXIT`).
TRAP_MKTEMP_ARG = r"-[dqt]+|[A-Za-z0-9_.]+|" + TRAP_TEMP_PATH.pattern  # round b3: never -u (dry run)
TRAP_MKTEMP = re.compile(r"\$\(mktemp(?: (?:" + TRAP_MKTEMP_ARG + r"))*\)")
# Round b2: a kill/wait target is one process: a positive integer, `$!` (also
# from a lower-case `pid=$!`, as the parser fills it in) or a job `%N`. Never a
# group or every process: `0`, `-1`, `-$$`, `-- -N`, an unresolved `$pid`.
TRAP_TARGET = re.compile(r"[1-9][0-9]*|\$!|%[1-9][0-9]*")
TRAP_SIGNAL = re.compile(r"-(?:[A-Z][A-Z0-9+-]*|[1-9][0-9]?)")  # -TERM, -KILL, -9
TRAP_SIGNAL_NAME = re.compile(r"(?:SIG)?[A-Z][A-Z0-9+-]*|[1-9][0-9]?")  # after `-s`
TRAP_STATUS = re.compile(r"\d+|\$\?|" + TRAP_VAR)
TRAP_PRINT_DOLLAR = re.compile(r"\$(?![?!$])")  # any $ but $?, $!, $$
TRAP_RM_FLAG = re.compile(r"-[rRfdv]+|--|--(?:force|recursive|dir|verbose)")


def _trap_rm_arg(a):
    """Round b2: a literal one-entry /tmp path or `$(mktemp …)`, as written or
    filled in from a variable set once on the line. An unresolved `$var` (no
    value on the line: it may come from the environment) is denied."""
    return bool(TRAP_RM_FLAG.fullmatch(a) or TRAP_MKTEMP.fullmatch(a) or TRAP_TEMP_PATH.fullmatch(a))


def _trap_kill_args(name, args):
    """Round b2: `kill [-SIG | -s SIG | -9] [--] target…`, `wait [target…]`;
    every target is one process (TRAP_TARGET)."""
    i = 0
    if name == "kill":
        if args[:1] == ["-s"] and len(args) > 1 and TRAP_SIGNAL_NAME.fullmatch(args[1]):
            i = 2
        elif args[:1] and TRAP_SIGNAL.fullmatch(args[0]):
            i = 1
        if args[i:i + 1] == ["--"]:
            i += 1
        if i >= len(args):
            return False  # no target (`kill -1` alone)
    return all(TRAP_TARGET.fullmatch(a) for a in args[i:])


def trap_static_ok(c):
    """True when one command of a trap body is harmless from its words alone
    (the table above). It never reads a file, globs, stats or starts a process."""
    if c.via or c.pipe_next or c.piped_in or c.trap_dynamic or c.trap_over:
        return False
    for op, _fd, target in c.redirects:
        if not ((op in (">", ">>", ">|", "&>", "&>>") and target == "/dev/null")
                or (op in (">&", "<&") and re.fullmatch(r"\d+|-", target))):
            return False
    if not all(TRAP_BODY_ASSIGN.fullmatch(n) for n in c.assigns):
        return False  # round b2: `IFS=/`, `PATH=…`: only lower-case names
    if not c.argv:
        return True  # `rc=$?`: an assignment (a `$(…)` in it is its own command)
    name, args = c.argv[0], c.argv[1:]
    if name in (":", "true", "false", "trap"):
        return True  # a nested trap's body is its own entry in the bodies
    if name in ("exit", "return"):
        return len(args) <= 1 and all(TRAP_STATUS.fullmatch(a) for a in args)
    if name in ("echo", "printf"):
        return not any(TRAP_PRINT_DOLLAR.search(a) or "`" in a for a in args) and not (
            name == "printf" and any(a.startswith("-v") for a in args))
    if name in ("kill", "wait"):
        return _trap_kill_args(name, args)
    if name == "rm":
        return bool(args) and all(_trap_rm_arg(a) for a in args)
    return False  # round b2: a standalone `mktemp` too (see trap_static)


def trap_static(bodies):
    """#70 option (b): the first trap body command outside the static table
    (as text, for the deny message), or None when every one is in it.
    Round b2: a `mktemp` passes only as the `$(mktemp …)` of an `rm` operand
    filled in from `tmp=$(mktemp …)` (one per such operand), never alone."""
    for _text, inner in bodies:
        made = sum(1 for c in inner if c.argv and c.argv[0] == "rm" and not c.via
                   for a in c.argv[1:] if TRAP_MKTEMP.fullmatch(a))
        for c in inner:
            if (c.argv[:1] == ["mktemp"] and made > 0 and not c.via and not c.assigns and not c.redirects
                    and not c.pipe_next and not c.piped_in
                    and all(re.fullmatch(TRAP_MKTEMP_ARG, a) for a in c.argv[1:])):
                made -= 1
                continue
            if not trap_static_ok(c):
                return " ".join(c.argv) or c.text or "?"
    return None


# Round b2: what a line can do that changes what an allowed body runs when the
# trap fires. Any of these anywhere on the line (bodies included) denies every
# trap of the line, parsing only:
# - commands that define aliases, shell options, hashed paths or builtins, or
#   load code: `alias true='git push'; trap true EXIT` (zsh, bash expand_aliases);
TRAP_POISON_CMDS = {"alias", "unalias", "shopt", "setopt", "unsetopt", "hash", "enable", "disable",
                    "emulate", "source", ".", "autoload", "functions", "unfunction"}
# - writes to variables the shell uses to find or split commands, or the
#   alias / function / command tables (bash and zsh);
TRAP_POISON_VARS = {"PATH", "IFS", "BASH_ENV", "ENV", "CDPATH", "BASH_ALIASES", "BASH_CMDS", "FPATH", "path",
                    "fpath", "cdpath", "aliases", "galiases", "saliases", "functions", "commands", "builtins",
                    "dis_aliases", "dis_functions", "dis_builtins", "reswords"}
# - a function definition (`true() { …; }`, `function rm { …; }`) at command
#   position, outside quotes (round b3: `echo ' function x '` is prose);
TRAP_FUNC_DEF = re.compile(r"(?:^|[;&|\n(){}])\s*(?:function\s+[^\s;&|()]|[^\s;&|()<>=$`'\"]+\s*\(\s*\))")
# Round b3: the special variables above as a word anywhere in the line, read or
# written by any command (`print -v PATH …`, `zstyle -s … PATH`, `$PATH`).
TRAP_POISON_WORD = re.compile(r"(?<![\w])(?:PATH|IFS|BASH_ENV|ENV|CDPATH|FPATH|BASH_ALIASES|BASH_CMDS)(?![\w])")
TRAP_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"}


def _mask_quotes(text):
    """`text` with what is inside quotes replaced by `x` (the quote characters
    and their positions kept): command-position checks then never see prose."""
    out, q, i, n = [], None, 0, len(text)
    while i < n:
        ch = text[i]
        if q is None:
            if ch == "\\":
                out.append("xx" if i + 1 < n else "x")
                i += 2
                continue
            if ch in "'\"":
                q = ch
            out.append(ch)
        elif ch == q:
            q = None
            out.append(ch)
        elif q == '"' and ch == "\\":
            out.append("xx" if i + 1 < n else "x")
            i += 2
            continue
        else:
            out.append("\n" if ch == "\n" else "x")
        i += 1
    return "".join(out)
# - an upper-case variable exported or declared (`export GIT_DIR=…`).
DECLARER_TEXT = re.compile(r"^\s*(?:(?:builtin|command)\s+)*(?:export|declare|typeset|local|readonly)\b(.*)$", re.S)
UPPER_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")


def _declared_names(c):
    m = DECLARER_TEXT.match(c.text or "")
    if not m and c.argv and c.argv[0] in NAMEREF_DECLARERS | {"export"}:
        m = DECLARER_TEXT.match(" ".join(c.argv))
    if not m:
        return set()
    return set(re.findall(r"(?<![\w$/=.-])([A-Za-z_][A-Za-z0-9_]*)(?=[=\s+\[]|$)", m.group(1)))


def _assigner_names(c):
    """Names a command assigns other than by `name=value`: `read d`, `mapfile a`,
    `printf -v d`, `getopts o d`, `for`/`select` (by text), declarers."""
    names = _declared_names(c)
    if c.argv and c.argv[0] in ASSIGNERS:
        args = c.argv[1:]
        for i, a in enumerate(args):
            if c.argv[0] == "printf":
                if not a.startswith("-v"):
                    continue  # `printf '%s' x` assigns nothing
                a = a[2:] or (args[i + 1] if i + 1 < len(args) else "")
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", a)
            if m:
                names.add(m.group(0))
    return names


def _trap_line_poison(cmds, bodies, command):
    """Round b2: why the line may change what its trap bodies run, or None."""
    every = list(cmds) + [x for _t, b in bodies for x in b]
    for c in every:
        if c.argv and (c.argv[0] in TRAP_POISON_CMDS or UNRESOLVED.search(c.argv[0]) or "`" in c.argv[0]):
            return "the line runs %s" % c.argv[0][:40]
        hit = (set(c.assigns) | _declared_names(c)) & TRAP_POISON_VARS
        if hit:
            return "the line sets %s" % sorted(hit)[0]
        up = [n for n in _declared_names(c) if UPPER_NAME.fullmatch(n)]
        if up:
            return "the line exports or declares %s" % up[0]
        if c.argv and c.argv[0] in ASSIGNERS and _assigner_names(c) & TRAP_POISON_VARS:
            return "the line sets %s" % sorted(_assigner_names(c) & TRAP_POISON_VARS)[0]
    for form in WRITE_FORMS:  # `((IFS=…))`, `for PATH in`, `aliases[true]=…`, `${IFS:=…}`
        for m in form.finditer(command):
            if m.group(1) in TRAP_POISON_VARS:
                return "the line sets %s" % m.group(1)
    m = TRAP_POISON_WORD.search(command)
    if m:
        return "the line names %s" % m.group(0)
    return None


def _trap_line_code(cmds, bodies, command):
    """Round b3: a line that builds or loads code the parser cannot follow, or
    defines a function: `eval`, `sh -c` / `bash -c` / `zsh -c`, `source`, `.`,
    `name() …`, `function name` (outside quotes, bodies included)."""
    for c in list(cmds) + [x for _t, b in bodies for x in b]:
        if c.via & {"eval", "shell"}:
            return "the line runs eval or a shell -c"
        if c.argv:
            name = os.path.basename(c.argv[0])
            if name in ("eval", "source", "."):
                return "the line runs %s" % name
            if name in TRAP_SHELLS and any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) for a in c.argv[1:]):
                return "the line runs %s -c" % name
    for text in [command] + [t for t, _b in bodies]:
        if TRAP_FUNC_DEF.search(_mask_quotes(text)):
            return "the line defines a function"
    return None


# Round b3: the values a body variable may hold, set once by a plain
# assignment at command position: a one-entry /tmp path, `$(mktemp …)`
# (never -u), `$!` (a pid) or `$?` (a status), optionally double-quoted.
TRAP_VAR_VALUE = re.compile(r"(\"?)(?:" + TRAP_TEMP_PATH.pattern + r"|\$\(mktemp(?: (?:-[dqt]+|[A-Za-z0-9_.]+|"
                            + TRAP_TEMP_PATH.pattern + r"))*\)|\$!|\$\?)\1(?=$|[\s;&|)'\"])")
TRAP_CMD_CHARS = set(";&|\n(){}'\"")  # a word right after one of these is at command position
TRAP_WORD = re.compile(r"(?<![\w/.\-$])[A-Za-z_][A-Za-z0-9_]*(?![\w])")


def _trap_body_vars(bodies, command):
    """Round b3 (deny outright, no modelling of writers): every variable a body
    reads must be lower-case, appear on the whole line exactly once as a plain
    `name=<value>` assignment at command position with a TRAP_VAR_VALUE, and
    everywhere else only as a plain `$name` / `${name}` read. Any other
    occurrence (a second assignment, also in another trap body, `read name`,
    `for name`, `print -v name`, `${name:=…}`, `{name}>`, `local name`, a bare
    word `name`) makes the value unknown: denied."""
    names = set()
    for text, _b in bodies:
        names.update(VAR_REF.findall(text))
    for name in sorted(names):
        if not TRAP_BODY_ASSIGN.fullmatch(name):
            return "the body reads %s (only lower-case script variables)" % name
    sets = dict.fromkeys(names, 0)
    # One pass over the line, whatever the number of names: each word `name`
    # (not part of a path `/tmp/x`, a file name `a.tmp` or an option `-d`;
    # `$name` reads are skipped by the look-behind).
    for m in TRAP_WORD.finditer(command):
        name = m.group(0)
        if name not in sets:
            continue
        s, e = m.start(), m.end()
        if command[s - 2:s] == "${" and command[e:e + 1] == "}":
            continue  # a plain read `${name}`
        prev = command[max(0, s - 200):s].rstrip(" \t")  # what comes before, blanks skipped (a newline counts)
        at_start = prev[-1:] in TRAP_CMD_CHARS if prev else s <= 200  # 200 spaces and more: not counted
        if command[e:e + 1] == "=" and at_start and TRAP_VAR_VALUE.match(command, e + 1):
            sets[name] += 1
            continue
        return "%s is used other than as one plain assignment and plain reads" % name
    for name in sorted(names):
        if sets[name] != 1:
            return "%s is not assigned exactly once" % name
    return None


def _trap_body_subst(bodies):
    """Round b3: arithmetic or command substitution in a body (`$((…))`, `$[…]`,
    `((…))`, `$(…)`, backticks) other than a `$(mktemp …)` filled in from a
    variable: its inner commands are not all seen by the parser. Denied."""
    for text, _b in bodies:
        rest = TRAP_MKTEMP.sub("", text)
        for mark in ("$((", "$[", "((", "$(", "`"):
            if mark in rest:
                return "the body has %s" % mark
    return None


def trap_findings(cmds, command):
    """#70: why the trap bodies of a parsed line are denied ([] when they pass):
    a body that cannot be checked (trap_bodies), a line that may change what a
    body runs (round b2: aliases, PATH/IFS, functions, a body variable set by
    `read`/`for`/…), or a body command outside the static table. Any error:
    denied. Parsing only, no I/O."""
    try:
        bodies, bad = trap_bodies(cmds, command)
        if bad:
            return ["trap body cannot be checked: " + bad[0][:120]]
        if not bodies:
            return []
        why = (_trap_line_code(cmds, bodies, command) or _trap_line_poison(cmds, bodies, command)
               or _trap_body_vars(bodies, command) or _trap_body_subst(bodies))
        if why:
            return ["trap body cannot be checked: " + why[:120]]
        unsafe = trap_static(bodies)
        return ["trap body command not allowed: " + unsafe[:120]] if unsafe else []
    except Exception as exc:
        return ["trap body cannot be checked: " + repr(exc)[:120]]


def all_commands(command):
    """walk() plus commands fed to a shell through `echo … | sh`."""
    cmds = walk(command)
    return cmds + feed_shell_from_echo(cmds)


def all_commands_partial(command):
    """(commands, unparsable): like all_commands, but a ParseError in the
    nested `echo … | sh` text does not discard the commands parsed so far.
    `unparsable` lists the piped texts that did not parse (empty when none).
    A ParseError in the line itself still raises."""
    cmds = walk(command)
    bad = []
    return cmds + feed_shell_from_echo(cmds, unparsable=bad), bad


# ---------------------------------------------------------------- raw helpers


DATA_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def strip_data_heredocs(command):
    """Text of `command` without heredoc bodies that are data (a PR body for
    `gh`, a file for `cat >`). Bodies fed to a shell or interpreter stay."""
    out, end, keep = [], None, False
    for line in command.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
                if keep:
                    out.append(line)
                continue
            if keep:
                out.append(line)
            continue
        out.append(line)
        m = DATA_HEREDOC.search(line)
        if m:
            end = m.group(2)
            head = line[: m.start()]
            seg = re.split(r"\$\(|[;&|(`]", head)[-1].split()
            first = os.path.basename(seg[0]) if seg else ""
            while seg and (first in WRAPPERS or ASSIGN.match(seg[0])):
                seg = seg[1:]
                first = os.path.basename(seg[0]) if seg else ""
            keep = first in SHELLS or first in INTERPRETERS or first in ("eval", "source", ".", "")
    return "\n".join(out)


def positional(args, takes_value=()):
    """Non-flag arguments, skipping the values of flags in `takes_value`."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i + 1 :])
            break
        if a.startswith("-") and len(a) > 1:
            if a in takes_value:
                i += 1
        else:
            out.append(a)
        i += 1
    return out


def opt(args, *names):
    """Value of the first of `names` (`--x v`, `--x=v`, `-xv` for one letter)."""
    for i, a in enumerate(args):
        if a == "--":
            break
        for n in names:
            if a == n and i + 1 < len(args):
                return args[i + 1]
            if n.startswith("--") and a.startswith(n + "="):
                return a.split("=", 1)[1]
            if len(n) == 2 and a.startswith(n) and len(a) > 2 and not a.startswith("--"):
                return a[2:].lstrip("=")
    return None


def resolve(path, cwd):
    """Absolute, normalised path for a word (no symlink resolution)."""
    p = _expand(path, {})
    if not os.path.isabs(p):
        p = os.path.join(cwd or "/", p)
    return os.path.normpath(p)
