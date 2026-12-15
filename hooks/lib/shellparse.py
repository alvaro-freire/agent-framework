"""Quote-aware shell parsing shared by the guard hooks. Python 3 stdlib only.

`walk(command)` turns one Bash tool command into the simple commands it runs,
in order, after stripping what only wraps another command:

    timeout 60 x, env A=1 x, nice -n 5 x, sudo x, nohup x, time x, command x,
    exec x, stdbuf -oL x, watch -n 2 x, xargs -n1 x   -> x  (via records them)
    coproc x, coproc NAME { x; }                      -> x  (and `NAME {`, zsh's reading;
                                                         marked .subshell, see below)
    bash -c '…', sh -c "…", zsh -lc …, eval …        -> the commands inside
    bash <<EOF … EOF, echo '…' | sh                   -> the commands inside
    $(…), `…`, <(…)                                   -> the commands inside,
                                                         before their parent
    k get pods                                        -> kubectl get pods

Each result is a `Simple`: argv (quotes removed, `~`, `$HOME` and variables
assigned earlier in the line expanded), its redirections, the assignments in
front of it, the commands its stdout is piped into, and how it was reached.

A coprocess runs in a subshell: commands reached through `coproc` (and the
compound body after it) carry `.subshell = True`, their assignments do not
reach later commands, and callers must not let their `cd` move the line.
Guards also judge a line that mentions `coproc` under `coproc_as_command()`
(the reading before #77, where `coproc` is a command name) and keep the
stricter verdict of the two readings.

This is a floor for hooks, not a shell: it never runs anything, and callers
must treat what it can't follow (an unknown `$VAR`, a script file) as unknown.
"""

import contextlib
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
KEYWORDS_LEAD = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "coproc"}
# `coproc NAME <one of these> …`: bash runs the compound command and NAME only
# names the coprocess; zsh runs NAME as a command. Both readings are walked.
COPROC_BODY = {"{", "if", "while", "until", "[["}
# Words that open / close a compound command, for the extent of a coproc body.
NEST_OPEN = {"{", "if", "while", "until", "for", "select", "case"}
NEST_CLOSE = {"}", "fi", "done", "esac"}
RESERVED = NEST_OPEN | NEST_CLOSE | {"then", "else", "elif", "do", "!", "[[", "time", "coproc", "in"}
COPROC_PREFIX = True  # False inside coproc_as_command()
KEYWORDS_ALONE = {"fi", "done", "}", "esac", "then", "else", "do", ";;"}
OPERATORS = ("&&", "||", "|&", ";;", ";", "|", "&")
REDIR = re.compile(r"(\d*)(>>|>\||>&|>|<<<|<<-|<<|<>|<&|<)")
ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$", re.S)
OUTPUT_OPS = {">", ">>", ">|", "&>", "&>>", "<>"}
MAX_DEPTH = 6


class ParseError(ValueError):
    pass


class Word:
    __slots__ = ("value", "subs", "quoted")

    def __init__(self, value, subs, quoted):
        self.value = value  # quotes removed; $(…) kept as text
        self.subs = subs    # inner command strings of $(…), `…`, <(…)
        self.quoted = quoted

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
        self.subshell = False   # runs in a coprocess: its cd/assignments stay there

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
    while i < n:
        c = s[i]
        if c in " \t\r\n;&|()":
            break
        if c in "<>":
            if s[i + 1 : i + 2] == "(":  # process substitution <( … )
                j = _match_paren(s, i + 2)
                subs.append(s[i + 2 : j - 1])
                buf.append(s[i:j])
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
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "(":
            j = _match_paren(s, i + 2)
            if s[i + 2 : i + 3] != "(":
                subs.append(s[i + 2 : j - 1])
            buf.append(s[i:j])
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "{":
            j = s.find("}", i)
            if j < 0:
                raise ParseError("unterminated ${")
            buf.append(s[i : j + 1])
            i = j + 1
            continue
        if c == "`":
            j = s.find("`", i + 1)
            if j < 0:
                raise ParseError("unterminated backtick")
            subs.append(s[i + 1 : j])
            buf.append(s[i : j + 1])
            i = j + 1
            continue
        buf.append(c)
        i += 1
    return Word("".join(buf), subs, quoted), i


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


@contextlib.contextmanager
def coproc_as_command():
    """walk() as before #77: `coproc` is a plain command name, no bash reading,
    no subshell marks. Guards judge a `coproc` line both ways."""
    global COPROC_PREFIX, KEYWORDS_LEAD
    saved = COPROC_PREFIX, KEYWORDS_LEAD
    COPROC_PREFIX, KEYWORDS_LEAD = False, KEYWORDS_LEAD - {"coproc"}
    try:
        yield
    finally:
        COPROC_PREFIX, KEYWORDS_LEAD = saved


def both_readings(command, judge):
    """[judge()] or, when `command` mentions coproc, [judge(), judge() under
    coproc_as_command()]: the caller keeps the stricter result."""
    out = [judge()]
    if "coproc" in command:
        with coproc_as_command():
            out.append(judge())
    return out


def _coproc_name_at(words, j):
    """words[j] is `coproc NAME <compound>` with NAME not a reserved word."""
    if words[j].value != "coproc" or words[j].quoted or j + 2 >= len(words):
        return False
    name, body = words[j + 1], words[j + 2]
    return (name.quoted or name.value not in RESERVED) and body.value in COPROC_BODY and not body.quoted


def _coproc_head(words):
    """(starts, nest) for a segment: whether a leading `coproc` keyword starts a
    coprocess here, and how many compound commands its leading keywords open
    (minus those they close; after a `coproc`, only those of its body). Linear
    in the leading words."""
    j, starts, nest = 0, False, 0
    while j < len(words) and not words[j].quoted:
        v = words[j].value
        if v == "coproc":
            starts, nest = True, 0  # what opened before it belongs to the parent
            j += 2 if _coproc_name_at(words, j) else 1
            continue
        if v in NEST_OPEN:
            nest += 1
        elif v in NEST_CLOSE:
            nest -= 1
        elif v not in KEYWORDS_LEAD:
            break
        j += 1
    return starts, nest


def _coproc_named(words):
    """The words bash runs for `[time|!|…] coproc NAME compound …` (nested ones
    too: `coproc A { coproc B if …`), else None. zsh only ever runs the first
    NAME, which walk() sees as it is. None too when walk() would skip the bash
    reading anyway (`for` head, lone `}`). One pass over the leading words."""
    j, k = 0, None
    while j < len(words) and words[j].value in KEYWORDS_LEAD and not words[j].quoted:
        if _coproc_name_at(words, j):
            j = k = j + 2  # skip NAME; the compound keyword is next
        else:
            j += 1
    if k is None or j >= len(words):
        return None
    rest = words[j:]
    if not rest[0].quoted and (rest[0].value in ("for", "case", "select", "function") or (
            len(rest) == 1 and rest[0].value in KEYWORDS_ALONE)):
        return None
    return rest


def walk(command, depth=0, vars_=None, bodies=None):
    """All simple commands `command` runs, in execution order (see module doc)."""
    if depth > MAX_DEPTH:
        raise ParseError("nested too deep")
    vars_ = {} if vars_ is None else vars_
    text, new_bodies = cut_heredocs(command)
    bodies = dict(bodies or {}, **new_bodies)
    out = []
    prev = None  # previous Simple in the current pipeline
    twin, arm = None, False  # bash reading of a `coproc NAME compound` link
    segs = []
    scope = 0  # compound commands still open inside a coprocess body
    for words, redirs, sep in _raw_segments(lex(text), bodies):
        sub = False
        if COPROC_PREFIX:
            starts, nest = _coproc_head(words)
            sub = scope > 0 or starts
            scope = max(0, scope + nest) if sub else 0
        segs.append((words, redirs, sep, False, sub))
        named = _coproc_named(words) if COPROC_PREFIX else None
        if named is not None:
            segs.append((named, redirs, sep, True, sub))
    for words, redirs, sep, is_twin, sub in segs:
        if is_twin:  # same pipeline slot as the zsh reading just walked
            prev, after = before, prev
        else:
            before = prev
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
            for w in rest[1:]:
                m = ASSIGN.match(w.value)
                if m:
                    c.assigns[m.group(1)] = _expand(m.group(3), vars_)
                    subs.extend((s, "assign") for s in w.subs)
            rest = []
        for w in rest:  # `env T="$(…)" cmd`, `make T=$(…)`: still an assignment
            subs.extend((s, "assign" if ASSIGN.match(w.value) else "arg") for s in w.subs)
        c.argv = [_expand(w.value, vars_) for w in rest]
        for op, fd, target in redirs:
            if op in ("<<", "<<-"):
                c.redirects.append((op, fd, target.value))
            else:
                subs.extend((s, "arg") for s in target.subs)
                c.redirects.append((op, fd, _expand(target.value, vars_)))
        c.subshell = sub
        if not c.argv and not sub:
            vars_.update(c.assigns)  # `A=x;` applies to later commands
        # commands inside $(…) run first
        for sub, how in subs:
            for inner in walk(sub, depth + 1, dict(vars_), bodies):
                if inner.captured is None:
                    inner.captured = how
                    inner.parent = c
                out.append(inner)
        expanded = _unwrap(c, depth, vars_, bodies)
        if sub:
            for e in expanded:
                e.subshell = True
        if prev is not None:
            prev.pipe_next.extend(expanded[:1])
            for e in expanded[:1]:
                e.piped_in = True
            # earlier links in the same pipeline see the whole rest of it
        if arm:
            twin.pipe_next.extend(expanded[:1])
        twin, arm = None, False
        out.extend(expanded)
        if is_twin:
            twin = expanded[-1] if expanded and sep in ("|", "|&") else None
            prev, arm = after, twin is not None
            continue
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
        return [c]
    return [c]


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
