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

# #77: the guards deny (or count as own work) any line with a `coproc` word in
# any spelling instead of modelling the keyword. mentions_coproc() checks the
# line in up to six forms: as written, with each `$'…'` decoded (bash rules,
# one escape at a time) and with the WHOLE line decoded that way (quote and
# comment context ignored: `echo "$'"; eval $'\x63oproc'`, `printf '\x63oproc'
# | bash`), each once as is and once with every expansion (`$x`, `$1`, `$@`,
# `${…}`, `$(…)`, `` `…` ``) removed, since `eval "co$x"proc` runs the
# keyword when $x is empty. In each form a `$` before a quote is dropped
# (`co$""proc`), then quotes and backslashes. Backstop (no modelling): a word
# that starts `co` and reaches a `$`, backquote, `{`, `(`, quote or
# backslash, with `proc` after a closing `)`, `}`, `]`, backquote, quote or
# backslash later on the line, counts as coproc (`co$(: ")")proc`).
# Unquoted brace expansion (`{co,:}proc`, `co{p..p}roc`) is expanded per word
# when the line has the letters c, o, p, r (or a `..` range), outside data
# heredoc bodies with a quoted delimiter; past the budget it counts as coproc
# (fail closed).
# A word boundary is whitespace, a shell metacharacter or one of `!{}$=`, so
# `coprocess` or `fix/coproc-77` do not match.
_ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S)
_ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n", "r": "\r",
                "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ANSI_HEX = {"x": re.compile(r"[0-9A-Fa-f]{1,2}"), "u": re.compile(r"[0-9A-Fa-f]{1,4}"),
             "U": re.compile(r"[0-9A-Fa-f]{1,8}")}
_ANSI_OCT = re.compile(r"[0-7]{1,3}")
_DOLLAR_QUOTE = re.compile(r"\$(?=['\"])")
_VAR_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]")
_LETTER_RANGE = re.compile(r"^([A-Za-z])\.\.([A-Za-z])(?:\.\.([-+]?\d+))?$")
_WORD_END = set(" \t\n;&|()<>")
BRACE_BUDGET = 400000  # characters of brace scanning per line before failing closed
COPROC_WORD = re.compile(r"(?:^|[\s;&|()<>{}!`$=])coproc(?=$|[\s;&|()<>{}`])")
_BACKSTOP_CO = re.compile(r"(?:^|[\s;&|()<>{}!`$=])co[^\s;&|()<>{}!`$='\"\\]*[$`{(\"'\\]")
_BACKSTOP_PROC = re.compile(r"[)}\]`\"'\\]proc(?=$|[\s;&|()<>{}`'\"\\])")
_SHELLY = re.compile(r"\b(?:eval|source|bash|zsh|dash|ksh|sh)\b|(?:^|[\s;&|(])\.\s")


def _ansi_c_decode(body):
    """A `$'…'` body as bash decodes it: \\xH{1,2}, \\uH{1,4}, \\UH{1,8},
    \\ooo, \\cX and the letter escapes; an escape bash does not know (or a
    malformed one) stays as written and never stops the rest."""
    out, i, n = [], 0, len(body)
    while i < n:
        ch = body[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        e = body[i + 1]
        if e in _ANSI_SIMPLE:
            out.append(_ANSI_SIMPLE[e])
            i += 2
        elif e in "01234567":
            m = _ANSI_OCT.match(body, i + 1)
            out.append(chr(int(m.group(), 8) & 0xFF))
            i = m.end()
        elif e in _ANSI_HEX:
            m = _ANSI_HEX[e].match(body, i + 2)
            if m:
                v = int(m.group(), 16)
                out.append(chr(v) if v <= 0x10FFFF else "?")
                i = m.end()
            else:
                out.append(body[i:i + 2])
                i += 2
        elif e == "c" and i + 2 < n:
            out.append(chr(ord(body[i + 2]) & 0x1F))
            i += 3
        else:
            out.append(body[i:i + 2])
            i += 2
    return "".join(out)


def _drop_expansions(text):
    """`text` with every parameter, command and arithmetic expansion removed
    (nesting counted, quotes not respected: more removals only find more)."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            out.append(text[i:i + 2])
            i += 2
        elif ch == "`":
            j = text.find("`", i + 1)
            i = n if j < 0 else j + 1
        elif ch == "$" and i + 1 < n and text[i + 1] in "{([":
            depth, j = 0, i + 1
            while j < n:
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c in "{([":
                    depth += 1
                elif c in "})]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            i = j + 1
        elif ch == "$" and _VAR_NAME.match(text, i + 1):
            i = _VAR_NAME.match(text, i + 1).end()
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _words(text):
    """Shell words of `text` as lists of (char, is_syntax): quote characters
    and backslashes dropped, quoted or escaped characters marked literal, a
    `${…}` kept literal."""
    words, cur, i, n, q = [], [], 0, len(text), None
    while i < n:
        ch = text[i]
        if q == "'":
            if ch == "'":
                q = None
            else:
                cur.append((ch, False))
            i += 1
        elif ch == "\\":
            if i + 1 < n:
                cur.append((text[i + 1], False))
            i += 2
        elif q == '"':
            if ch == '"':
                q = None
            else:
                cur.append((ch, False))
            i += 1
        elif ch in "'\"":
            q = ch
            i += 1
        elif ch in _WORD_END:
            if cur:
                words.append(cur)
            cur = []
            i += 1
        elif ch == "$" and i + 1 < n and text[i + 1] == "{":
            j = text.find("}", i)
            j = n if j < 0 else j + 1
            cur.extend((c, False) for c in text[i:j])
            i = j
        else:
            cur.append((ch, True))
            i += 1
    if cur:
        words.append(cur)
    return words


def _brace_group(word):
    """(open, close, alternatives) for the first brace expansion in `word`,
    else None. One pass with a stack."""
    stack, commas = [], {}
    for k, (ch, syn) in enumerate(word):
        if not syn:
            continue
        if ch == "{":
            stack.append(k)
            commas[k] = []
        elif ch == "," and stack:
            commas[stack[-1]].append(k)
        elif ch == "}" and stack:
            o = stack.pop()
            if commas[o]:
                cuts = [o] + commas[o] + [k]
                return o, k, [word[a + 1:b] for a, b in zip(cuts, cuts[1:])]
            if 4 <= k - o - 1 <= 24:  # `a..z` or `a..z..N`: never copy a long slice
                m = _LETTER_RANGE.match("".join(c for c, _s in word[o + 1:k]))
                if m:
                    lo, hi = ord(m.group(1)), ord(m.group(2))
                    inc = abs(int(m.group(3) or 1)) or 1  # bash: sign ignored, 0 means 1
                    step = inc if hi >= lo else -inc
                    return o, k, [[(chr(c), False)] for c in range(lo, hi + (1 if step > 0 else -1), step)]
    return None


def _brace_expand(word, budget):
    """Every string `word` brace-expands to, or None once `budget` (a one-item
    list of characters left) runs out."""
    budget[0] -= len(word)
    if budget[0] < 0:
        return None
    g = _brace_group(word)
    if g is None:
        return ["".join(c for c, _s in word)]
    o, k, alts = g
    out = []
    for alt in alts:
        sub = _brace_expand(word[:o] + alt + word[k + 1:], budget)
        if sub is None:
            return None
        out.extend(sub)
    return out


def _backstop(form):
    """A word starting `co` that reaches an expansion or quote character, and
    a `proc` after a closing character later on: counts as coproc."""
    m = _BACKSTOP_CO.search(form)
    return bool(m and _BACKSTOP_PROC.search(form, m.end() - 1))


def _coproc_in(form, budget):
    """True when one form of the line has the word, plainly, by the backstop
    or after brace expansion (or the expansion is too big to check)."""
    form = _DOLLAR_QUOTE.sub("", form)
    plain = re.sub(r"[\\'\"]", "", form)
    if COPROC_WORD.search(plain) or _backstop(form) or _backstop(plain):
        return True
    if "{" not in form or not ("," in form or ".." in form):
        return False
    if ".." not in plain and not all(ch in plain for ch in "copr"):
        return False
    outer = strip_data_heredocs(form, quoted_only=True)
    if not _SHELLY.search(outer):
        form = outer  # brace expansion never happens in a data heredoc body
    for word in _words(form):
        if not any(syn and ch == "{" for ch, syn in word):
            continue
        exp = _brace_expand(word, budget)
        if exp is None or any(COPROC_WORD.search(e) for e in exp):
            return True
    return False


def mentions_coproc(command):
    """True when `command` has a `coproc` word in any spelling (see above).
    Needs no parse; brace expansion is capped by BRACE_BUDGET. The last
    answer is kept: a hook asks twice about the same line."""
    if not isinstance(command, str):
        return False
    if _COPROC_LAST[0] == command:
        return _COPROC_LAST[1]
    text = command.replace("\\\n", "")
    forms = [text]
    if "$'" in text:
        forms.append(_ANSI_C.sub(lambda m: _ansi_c_decode(m.group(1)), text))
    if "\\" in text:
        forms.append(_ansi_c_decode(text))  # over-decoding only finds more
    for f in list(forms):
        forms.append(_drop_expansions(f))
    budget = [BRACE_BUDGET]
    found = any(_coproc_in(f, budget) for f in dict.fromkeys(forms))  # each distinct form once
    _COPROC_LAST[:] = [command, found]
    return found


_COPROC_LAST = [None, False]  # (command, answer) of the last mentions_coproc call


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


def walk(command, depth=0, vars_=None, bodies=None):
    """All simple commands `command` runs, in execution order (see module doc)."""
    if depth > MAX_DEPTH:
        raise ParseError("nested too deep")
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


def strip_data_heredocs(command, quoted_only=False):
    """Text of `command` without heredoc bodies that are data (a PR body for
    `gh`, a file for `cat >`). Bodies fed to a shell or interpreter stay, and
    with `quoted_only` so do bodies with an unquoted delimiter (they expand)."""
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
            keep = first in SHELLS or first in INTERPRETERS or first in ("eval", "source", ".", "") or (
                quoted_only and not m.group(1))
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
