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

import bisect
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


def _fail_closed(fn):
    """Entry points never raise anything but ParseError: a RecursionError (deep
    `${` nesting) or any other crash is a line the parser cannot read, and the
    guards fail closed on it."""

    @functools.wraps(fn)
    @_budgeted
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ParseError:
            raise
        except RecursionError:
            raise ParseError("nested too deep")
        except Exception as exc:
            raise ParseError("parser failed: %r" % (exc,))

    return wrapped


# Characters `_arith_end` may scan in one whole parse. The outermost
# `_budgeted` call (an entry point such as all_commands, walk or cut_heredocs,
# or a direct lex / `_in_quotes` call) sets `_BUDGET`; every nested walk, lex,
# `_in_quotes` and `_lex_spans` call shares it, so the total is bounded.
_ARITH_BUDGET = 1_000_000
_BUDGET = None


def _budgeted(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        global _BUDGET
        if _BUDGET is not None:
            return fn(*args, **kwargs)
        _BUDGET = [_ARITH_BUDGET]
        try:
            return fn(*args, **kwargs)
        finally:
            _BUDGET = None

    return wrapped


class Word:
    __slots__ = ("value", "subs", "quoted", "lead_eq", "assign_eq")

    def __init__(self, value, subs, quoted, lead_eq=False, assign_eq=False):
        self.value = value  # quotes removed; $(…) kept as text
        self.subs = subs    # inner command strings of $(…), `…`, <(…)
        self.quoted = quoted
        self.lead_eq = lead_eq  # starts with an unquoted `=` (zsh EQUALS, #71)
        self.assign_eq = assign_eq  # `name==…` written with an unquoted `==`

    def __repr__(self):
        return "Word(%r)" % self.value


class _EqWord(str):
    """A word that began with an unquoted `=`. If it ends up as the command
    word, zsh (EQUALS on by default) runs the command whose name follows the
    `=`, so `_unwrap` strips the `=` there. Anywhere else it is a plain str."""


class _Sub(str):
    """The text of a `$(…)`, backtick or `<(…)` substitution, with `off`, its
    start in the text the lexer read. Anywhere else it is a plain str."""

    __slots__ = ("off",)

    def __new__(cls, text, off):
        obj = str.__new__(cls, text)
        obj.off = off
        return obj


def _shift(subs, d):
    return [_Sub(x, getattr(x, "off", 0) + d) for x in subs]


# When a list, the lexer records here the comments, single-quoted strings and
# heredoc operators it reads, as (kind, start, end) in the text it was given
# (`_lex_spans`).
_TRACE = None


def _trace(kind, a, b):
    if _TRACE is not None:
        _TRACE.append((kind, a, b))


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


_ANSI_SIMPLE = {"a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "n": "\n",
                "r": "\r", "t": "\t", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}


def _ansic(s, i):
    """`$'…'` with s[i] the opening quote. Returns (decoded text, index past the
    closing quote). Backslash escapes are modelled; one the parser cannot
    decode (\\c, \\u, \\U) fails closed."""
    n, buf, cut, start = len(s), [], False, i
    i += 1
    while i < n:
        c = s[i]
        if c == "'":
            _trace("'", start, i + 1)
            return "".join(buf), i + 1
        if c != "\\":
            if not cut:
                buf.append(c)
            i += 1
            continue
        d = s[i + 1 : i + 2]
        if d in _ANSI_SIMPLE and d:
            if not cut:
                buf.append(_ANSI_SIMPLE[d])
            i += 2
        elif d == "x":
            m = re.match(r"[0-9A-Fa-f]{1,2}", s[i + 2 :])
            if not m:
                raise ParseError("bad \\x escape in $'…'")
            code = int(m.group(0), 16)
            cut = cut or code == 0  # bash ends the string at a NUL
            if not cut:
                buf.append(chr(code))
            i += 2 + len(m.group(0))
        elif d and d in "01234567":
            m = re.match(r"[0-7]{1,3}", s[i + 1 :])
            code = int(m.group(0), 8) & 0xFF
            cut = cut or code == 0
            if not cut:
                buf.append(chr(code))
            i += 1 + len(m.group(0))
        else:
            raise ParseError("unsupported escape in $'…'")
    raise ParseError("unterminated $'")


def _find_backtick(s, i):
    """Index of the backtick closing the one opened just before s[i]."""
    n = len(s)
    while i < n:
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == "`":
            return i
        i += 1
    raise ParseError("unterminated backtick")


def _match_brace(s, i, in_dq=False, subs=None):
    """Index just past the `}` closing the `${` whose `{` is s[i-1]. Quotes and
    nested `${`/`$(` inside are skipped. Inside double quotes bash's treatment of
    a quote in the word differs by version, so any quote there fails closed.
    Command substitutions in the word (`${x:-$(cmd)}`) run, so when `subs` is a
    list their inner commands are appended to it."""
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "}":
            return i + 1
        if c in "'\"`":
            if in_dq:
                raise ParseError("quote inside ${…} in double quotes")
            if c == "'":
                j = s.find("'", i + 1)
                if j < 0:
                    raise ParseError("unterminated quote")
                _trace("'", i, j + 1)
                i = j + 1
            elif c == '"':
                j = _skip_dquote(s, i + 1)
                if subs is not None:  # `${x:-"$(cmd)"}`: the substitution runs
                    subs.extend(_shift(_dquote_subs(s[i + 1 : j - 1]), i + 1))
                i = j
            else:
                j = _find_backtick(s, i + 1)
                if subs is not None:
                    subs.append(_Sub(s[i + 1 : j], i + 1))
                i = j + 1
            continue
        if c in "<>" and s[i + 1 : i + 2] == "(" and not in_dq:  # process substitution
            j = _match_paren(s, i + 2)
            if subs is not None:
                subs.append(_Sub(s[i + 2 : j - 1], i + 2))
            i = j
            continue
        if c == "$":
            nxt = s[i + 1 : i + 2]
            if nxt == "{":
                i = _match_brace(s, i + 2, in_dq, subs)
                continue
            if nxt == "(":
                j = _match_paren(s, i + 2)
                if subs is not None and not (s[i + 2 : i + 3] == "(" and _arith_end(s, i + 1)):
                    subs.append(_Sub(s[i + 2 : j - 1], i + 2))
                i = j
                continue
            if nxt == "'" and not in_dq:
                i = _ansic(s, i + 1)[1]
                continue
        i += 1
    raise ParseError("unterminated ${")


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
        if c == "$" and s[i + 1 : i + 2] == "'":
            i = _ansic(s, i + 1)[1]
            continue
        if c == "$" and s[i + 1 : i + 2] == "{":
            i = _match_brace(s, i + 2)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ParseError("unterminated $(")


_ARITH_TOKEN_START = " \t\r\n+-*/%<>=!&|^~?:,;()"


def _arith_end(s, i):
    """For `((` at s[i]: the index just past its closing `))` when it is
    arithmetic, else None. bash (parse_arith_cmd) and zsh read `((` as
    arithmetic only when the `)` matching the second `(` is followed at once by
    `)`; otherwise `(( cmd ) )` is two nested subshells and `$((cmd) )` is
    `$( (cmd) )`, and the command runs. The scan is charged to the parse's
    shared budget, which bounds the rescans of deeply nested `((((…`.

    A span read as arithmetic fails closed (ParseDisagreement) when it holds
    - a `#` that starts a token: bash 3.2 and zsh may read `$(( #x))` as
      `$( ( #x))`, a subshell whose comment runs to the end of the line, and
      then run the line after a `<<E` this parser cut as a heredoc;
    - a quote or a backslash: zsh finds the closing `))` without regard to
      quotes, so `((cmd; echo ')'))` runs cmd there."""
    k = _match_paren(s, i + 2)
    budget = _BUDGET if _BUDGET is not None else [_ARITH_BUDGET]
    budget[0] -= k - i
    if budget[0] < 0:
        raise ParseError("parentheses nested too deep to read")
    if s[k : k + 1] != ")":
        return None
    body = s[i + 2 : k - 1]
    if "'" in body or '"' in body or "\\" in body:
        raise ParseDisagreement("scanner/parser disagreement: a quote or backslash inside "
                                "`((…))` (zsh ignores quotes when it looks for `))`)")
    for m in re.finditer("#", body):
        a = m.start()
        if a == 0 or body[a - 1] in _ARITH_TOKEN_START:
            raise ParseDisagreement("scanner/parser disagreement: a `#` starting a word inside "
                                    "`((…))` (a comment for shells that read `( (…`)")
    return k + 1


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
        if c == "$" and s[i + 1 : i + 2] == "{":
            i = _match_brace(s, i + 2, True)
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
            if not (inner[i + 2 : i + 3] == "(" and _arith_end(inner, i + 1)):  # $(( arithmetic ))
                subs.append(_Sub(inner[i + 2 : k - 1], i + 2))
            i = k
            continue
        if c == "`":
            j = i + 1
            while j < n and inner[j] != "`":
                j += 2 if inner[j] == "\\" else 1
            if j >= n:
                raise ParseError("unterminated backtick")
            subs.append(_Sub(inner[i + 1 : j], i + 1))
            i = j + 1
            continue
        i += 1
    return subs


@_budgeted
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
            if i and s[i - 1] == "\r":
                # bash and zsh do not break words at a carriage return, so this
                # `#` is inside a word there (`printf x\r#c ; cmd` runs cmd),
                # while lex, which skips `\r` as a blank, would read a comment.
                raise ParseDisagreement("scanner/parser disagreement: a `#` after a carriage "
                                        "return is a comment for the parser but not for bash")
            j = s.find("\n", i)
            j = n if j < 0 else j
            _trace("#", i, j)
            i = j
            continue
        if c in "()":
            if c == "(" and s[i + 1 : i + 2] == "(":  # (( arithmetic ))
                j = _arith_end(s, i)
                if j is not None:
                    i = j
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
                if rop in ("<<", "<<-"):
                    _trace("<<", m.start(2), m.end(2))
                out.append(("redir", fd, rop))
                i = m.end()
                continue
        word, i = _read_word(s, i)
        out.append(("w", word))
    return out


_ASSIGN_EQ = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?==")


def _read_word(s, i):
    n, buf, subs, quoted = len(s), [], [], False
    lead_eq = s[i : i + 1] == "="  # zsh EQUALS: a leading unquoted `=` (#71)
    assign_eq = bool(_ASSIGN_EQ.match(s, i))  # `x==git`, not `x='=git'`
    while i < n:
        c = s[i]
        if c in " \t\r\n;&|()":
            break
        if c in "<>":
            if s[i + 1 : i + 2] == "(":  # process substitution <( … )
                j = _match_paren(s, i + 2)
                subs.append(_Sub(s[i + 2 : j - 1], i + 2))
                buf.append(s[i:j])
                i = j
                continue
            break
        if c == "\\":
            if i + 1 < n and s[i + 1] != "\n":  # backslash-newline: removed
                buf.append(s[i + 1])
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ParseError("unterminated quote")
            _trace("'", i, j + 1)
            buf.append(s[i + 1 : j])
            quoted = True
            i = j + 1
            continue
        if c == "$" and s[i + 1 : i + 2] == "'":  # ANSI-C quoting $'…'
            text, i = _ansic(s, i + 1)
            buf.append(text)
            quoted = True
            continue
        if c == "$" and s[i + 1 : i + 2] == '"':  # localized "…": same as "…"
            i += 1
            continue
        if c == '"':
            quoted = True
            j = _skip_dquote(s, i + 1)
            inner = s[i + 1 : j - 1]
            subs.extend(_shift(_dquote_subs(inner), i + 1))
            buf.append(re.sub(r"\\([\"\\$`\n])", lambda m: "" if m.group(1) == "\n" else m.group(1), inner))
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "(":
            j = _match_paren(s, i + 2)
            if not (s[i + 2 : i + 3] == "(" and _arith_end(s, i + 1)):  # `$((cmd) )` runs cmd
                subs.append(_Sub(s[i + 2 : j - 1], i + 2))
            buf.append(s[i:j])
            i = j
            continue
        if c == "$" and s[i + 1 : i + 2] == "{":
            j = _match_brace(s, i + 2, False, subs)
            buf.append(s[i:j])
            i = j
            continue
        if c == "`":
            j = _find_backtick(s, i + 1)
            subs.append(_Sub(s[i + 1 : j], i + 1))
            buf.append(s[i : j + 1])
            i = j + 1
            continue
        buf.append(c)
        i += 1
    return Word("".join(buf), subs, quoted, lead_eq, assign_eq), i


HEREDOC_OP = re.compile(r"(?<!<)<<(-?)[ \t]*(?!__HEREDOC)(?=[A-Za-z_'\"\\])")
_HD_COUNTER = [0]
_HD_END = " \t\n;&|()<>"


def _hd_word(line, i):
    """The heredoc delimiter word starting at line[i]: (delimiter with its quotes
    removed, index past the word, whether any part was quoted). bash strips quotes and backslashes from the
    whole word, so `E"O"F` and `E\\OF` both end at a line `EOF`. A word that holds
    anything else (`$x`, a backtick, `$'…'`, an escape in "…") fails closed."""
    n, buf, quoted = len(line), [], False
    while i < n and line[i] not in _HD_END:
        c = line[i]
        if c == "'":
            j = line.find("'", i + 1)
            if j < 0:
                raise ParseError("unterminated quote in heredoc delimiter")
            buf.append(line[i + 1 : j])
            quoted = True
            i = j + 1
        elif c == '"':
            j = line.find('"', i + 1)
            if j < 0:
                raise ParseError("unterminated quote in heredoc delimiter")
            if re.search(r"[$`\\]", line[i + 1 : j]):
                raise ParseError("unsupported heredoc delimiter")
            buf.append(line[i + 1 : j])
            quoted = True
            i = j + 1
        elif c == "\\":
            if i + 1 >= n:
                raise ParseError("unsupported heredoc delimiter")
            buf.append(line[i + 1])
            quoted = True
            i += 2
        elif c in "$`":
            raise ParseError("unsupported heredoc delimiter")
        else:
            buf.append(c)
            i += 1
    return "".join(buf), i, quoted


@_budgeted
def _in_quotes(line, pos):
    """True when `pos` is inside quotes (a `$(` inside "…" starts fresh).
    `line` may hold earlier lines too, so a quote opened on one line
    (`python3 -c "` …) still counts on the next. Comments are skipped."""
    q, stack, i = None, [], 0
    while i < pos:
        ch = line[i]
        if ch == "\\" and q != "'":
            if i + 1 == pos:
                return True  # `\<<EOF`: the first `<` is escaped, not a heredoc
            i += 2
            continue
        if q != "'" and ch == "$" and line.startswith("$((", i) and _arith_end(line, i + 1):
            j = _match_paren(line, i + 2)  # `$((1<<EOF))`: arithmetic
            if j > pos:
                return True
            i = j
            continue
        if q is None and ch == "$" and line.startswith("$'", i):
            j = _ansic(line, i + 1)[1]  # `$'\''` holds an escaped quote
            if j > pos:
                return True
            i = j
            continue
        if q != "'" and ch == "$" and line.startswith("$[", i):
            depth, k = 1, i + 2  # `$[1<<EOF]`: old-style arithmetic
            while k < len(line) and depth:
                depth += (line[k] == "[") - (line[k] == "]")
                k += 1
            if k > pos or depth:
                return True
            i = k
            continue
        if q is None and ch == "(" and line.startswith("((", i) and _arith_end(line, i):
            j = _match_paren(line, i + 1)  # `((1<<EOF))`, `for ((i=1<<EOF;;))`
            if j > pos:
                return True
            i = j
            continue
        if q != "'" and ch == "$" and line.startswith("${", i):
            j = _match_brace(line, i + 2, q == '"')
            if j > pos:
                return True
            i = j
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


class _LineScanner:
    """One left-to-right pass over physical lines, keeping the quote state
    between them, so that a continuation (a line ending in an odd run of
    backslashes outside single quotes, `$'…'` and comments) is found in time
    linear in the text, however many lines are continued."""

    def __init__(self):
        self.stack = [["top", False, 0]]  # frames: kind, in double quotes, paren depth
        self.sq = False
        self.ansic = False
        self.prev = "\n"

    def feed(self, s):
        """Scan one physical line. True when it ends in a continuation.
        `comment` tells whether the line ended in a comment."""
        stack, n, j = self.stack, len(s), 0
        self.comment = False
        while j < n:
            c = s[j]
            if self.sq:
                k = s.find("'", j)
                if k < 0:
                    j = n
                    break
                self.sq, j, self.prev = False, k + 1, "'"
                continue
            if self.ansic:
                if c == "\\":
                    j += 2
                    continue
                if c == "'":
                    self.ansic = False
                j += 1
                continue
            if c == "\\":
                if j + 1 >= n:
                    return True
                j, self.prev = j + 2, "x"
                continue
            fr, nxt = stack[-1], s[j + 1 : j + 2]
            if c == "`":
                if fr[0] == "bt":
                    stack.pop()
                else:
                    stack.append(["bt", False, 0])
            elif c == "$" and nxt in ("(", "{"):
                stack.append(["cmd" if nxt == "(" else "brace", False, 0])
                j += 1
                c = nxt
            elif fr[1]:
                if c == '"':
                    fr[1] = False
            elif c == "'":
                self.sq = True
            elif c == '"':
                fr[1] = True
            elif c == "$" and nxt == "'":
                self.ansic = True
                j += 1
            elif c == "#" and fr[0] != "brace" and self.prev in " \t\n;&|()<>":
                self.comment = True  # `#` starting a token; never inside `${…}`
                self.comment_at = j
                j = n
                break  # a comment: its trailing backslash continues nothing
            elif fr[0] == "cmd" and c == "(":
                fr[2] += 1
            elif fr[0] == "cmd" and c == ")":
                if fr[2]:
                    fr[2] -= 1
                else:
                    stack.pop()
            elif fr[0] == "brace" and c == "}":
                stack.pop()
            self.prev = c
            j += 1
        self.prev = "\n"
        return False


def _odd_backslashes(line):
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


@_fail_closed
def cut_heredocs(command):
    """See `_cut_heredocs`. Rare constructs (`_rare_joins`, `_rare_shapes`) are
    checked first: on the raw text for joins, on the text outside quoted
    heredoc bodies for the rest. When the cut itself fails, the line is denied
    anyway, so the raw text is checked to name the rare construct if it has one.
    Lines too large to read in time (`_too_large`) are denied before anything."""
    _too_large(command)
    _rare_joins(command)
    try:
        return _cut_heredocs(command)
    except (RareConstruct, TooLarge):
        raise
    except Exception:
        _rare_shapes(command)
        raise


class TooLarge(ParseError):
    """The line is too large for the parser to read well inside the hook's
    5 s timeout (Claude Code treats a timed-out hook as allow), so it is
    denied before any superlinear pass. See `_too_large`."""


# Bounds for the passes whose cost grows faster than the text:
# - `_cut_heredocs` rescans all the shell text before each heredoc operator
#   with `_in_quotes` (and maps every join of a line through its operators):
#   at most 64 `<<` in the line, and at most `_MAX_HEREDOC_SCAN` bytes
#   rescanned in all (counted before each rescan);
# - `_close_pipelines` gives each command the whole rest of its pipeline, and
#   the guards walk it per command: at most 256 `|` in the shell text
#   (counted after the heredoc cut, so a body full of `|` is fine);
# - every pass is linear, but `lex` runs twice when the line has a join or a
#   heredoc (`_check_scanner`) and `walk` re-lexes each substitution level, so
#   the shell text outside heredoc bodies is bounded too, and the whole input
#   (bodies included) so that the cut itself stays short.
# Sizes are UTF-8 bytes (a lone surrogate counts as 3).
_MAX_HEREDOC_OPS = 64
_MAX_PIPES = 256
_MAX_HEREDOC_SCAN = 128 << 10
_MAX_TEXT = 512 << 10
_MAX_SHELL_TEXT = 32 << 10


def _nbytes(s):
    return len(s) if s.isascii() else len(s.encode("utf-8", "surrogatepass"))


def too_large(command):
    """Raise TooLarge when `command` is over the bounds a hook can check
    before any other work: the input size and the number of `<<`.
    Cheap (one encode and one count); hooks may call it first."""
    if len(command) > _MAX_TEXT or _nbytes(command) > _MAX_TEXT:
        raise TooLarge("too large to check in time: over %d KiB (UTF-8 bytes)" % (_MAX_TEXT >> 10))
    ops = command.count("<<")
    if ops > _MAX_HEREDOC_OPS:
        raise TooLarge("too large to check in time: %d `<<` (heredoc operators; at most %d)"
                       % (ops, _MAX_HEREDOC_OPS))


_too_large = too_large


def _cut_heredocs(command):
    """Move heredoc bodies out of the text (they are not shell), leaving a
    unique placeholder delimiter. Returns (text, {placeholder: body}).
    A backslash-newline outside single quotes is joined first, as bash does
    before it reads the structure: `<<E\\⏎OF` is the delimiter `EOF`. One left
    in single quotes or a comment next to a `<<` fails closed. The end of a
    body is the delimiter compared exactly (tabs stripped for `<<-` only); in
    an unquoted body a backslash-newline joins lines first."""
    lines, out, bodies, i = command.split("\n"), [], {}, 0
    scan = _LineScanner()
    # What the scanner decided, for `_check_scanner`: positions in the text
    # returned of each join, of each trailing backslash it left (and why), and
    # of each heredoc operator it cut.
    joins, kept, cuts, base = [], [], [], 0
    rescanned = 0  # bytes `_in_quotes` rescans for heredoc operators (`_MAX_HEREDOC_SCAN`)
    while i < len(lines):
        parts = [lines[i]]
        i += 1
        lj, acc = [], 0
        while scan.feed(parts[-1]) and i < len(lines):
            parts[-1] = parts[-1][:-1]
            acc += len(parts[-1])
            lj.append(acc)
            parts.append(lines[i])
            i += 1
        line = "".join(parts)
        # Where the scanner saw a comment start on this line (it reads
        # `$(( #x))` as `$( ( #x…`, as bash 3.2 and zsh may): no heredoc
        # operator after it may be cut, whatever `_in_quotes` says.
        scom = len(line) - len(parts[-1]) + scan.comment_at if scan.comment else None
        lk = None
        if i < len(lines) and _odd_backslashes(parts[-1]):
            why = "comment" if scan.comment else "quoted" if (scan.sq or scan.ansic) else "other"
            lk = (len(line) - 1, why)
        if line.endswith("\\") and i < len(lines) and "<<" in line:
            raise ParseError("backslash-newline next to a heredoc operator")
        pend = []

        res, last, pos, before, reps = [], 0, 0, None, []
        while True:
            m = HEREDOC_OP.search(line, pos)
            if not m:
                break
            if before is None:
                before = "\n".join(out) + "\n" if out else ""
                before_b = _nbytes(before)
            rescanned += before_b + _nbytes(line[: m.start()])
            if rescanned > _MAX_HEREDOC_SCAN:
                raise TooLarge("too large to check in time: its heredoc operators would rescan over "
                               "%d KiB (UTF-8 bytes) of shell text" % (_MAX_HEREDOC_SCAN >> 10))
            if _in_quotes(before + line, len(before) + m.start()):
                pos = m.end()
                continue
            if scom is not None and m.start() > scom:
                raise ParseDisagreement("scanner/parser disagreement: a heredoc operator the line "
                                        "scanner reads inside a comment")
            delim, end, quoted = _hd_word(line, m.end())
            if re.search(r"[ \t\r]", delim):
                _rare("a heredoc delimiter holding a blank or carriage return")
            _HD_COUNTER[0] += 1
            key = "__HEREDOC%d__" % _HD_COUNTER[0]
            pend.append((key, delim, m.group(1) == "-", quoted))
            res.append(line[last : m.start()])
            res.append("<<" + key)
            reps.append((m.start(), end, len(key) + 2))
            last = pos = end
        res.append(line[last:])
        out.append("".join(res))
        shift = 0
        for a, b, k in reps:
            cuts.append(base + a + shift)
            shift += k - (b - a)

        def at(p, reps=reps):  # line position -> position in the text returned
            d = 0
            for a, b, k in reps:
                if p >= b:
                    d += k - (b - a)
                elif p > a:
                    return None  # inside a heredoc delimiter word (`<<E\⏎OF`)
            return base + p + d

        joins.extend(q for q in map(at, lj) if q is not None)
        if lk is not None and at(lk[0]) is not None:
            kept.append((at(lk[0]), lk[1]))
        base += len(out[-1]) + 1
        for key, delim, dash, quoted in pend:
            body = []
            while i < len(lines):
                bp = [lines[i]]
                i += 1
                if not quoted and _odd_backslashes(bp[-1]) and i < len(lines):
                    _rare("a backslash-newline in an unquoted heredoc body")
                while not quoted and _odd_backslashes(bp[-1]) and i < len(lines):
                    bp[-1] = bp[-1][:-1]
                    bp.append(lines[i])
                    i += 1
                ln = "".join(bp)
                if ln == delim or (dash and ln.lstrip("\t") == delim):  # bash: raw or tab-stripped
                    break
                body.append(ln)
            bodies[key] = "\n".join(body)
            if not quoted and re.search(r"\$[({[]|`", bodies[key]):
                _rare_shapes(bodies[key], skip_quotes=False)  # an unquoted body expands these; `'` is data
    text = "\n".join(out)
    if len(text) > _MAX_SHELL_TEXT or _nbytes(text) > _MAX_SHELL_TEXT:
        raise TooLarge("too large to check in time: over %d KiB (UTF-8 bytes) of shell text outside "
                       "heredoc bodies" % (_MAX_SHELL_TEXT >> 10))
    pipes = text.count("|")
    if pipes > _MAX_PIPES:
        raise TooLarge("too large to check in time: %d `|` (pipeline links; at most %d)" % (pipes, _MAX_PIPES))
    _rare_shapes(text)
    if joins or kept or cuts:
        _check_scanner(text, joins, kept, cuts)
    return text, bodies


class ParseDisagreement(ParseError):
    """The line scanner and the lexer read a line differently (one sees a
    comment, quotes or a continuation where the other does not), so it is not
    known which reading bash follows. Fail closed."""


class RareConstruct(ParseDisagreement):
    """The line uses a construct where this parser and real shells (bash 3.2,
    bash 5, zsh) were found to disagree about comments, grouping, arithmetic or
    heredocs (PR #74, review rounds 2-7). It is not modelled: the line fails
    closed. See `_rare_shapes`."""


# A `#` right after one of these may start a comment in some shell.
_WORD_START = " \t\r\n;&|()<>`'\""
# Inside `((…))` a token also starts after an arithmetic operator.
_ARITH_WORD_START = _WORD_START + "+-*/%=!^~?:,"
# A join (backslash-newline) that makes one of these pairs.
_RARE_JOINS = ("((", "))", "$(", "${", "$[")


def _rare(why):
    raise RareConstruct("rare construct the shells read differently: " + why)


_DOLLAR_RUN = re.compile(r"\${2,}['{]")


def _rare_joins(command):
    """Fail closed on a backslash-newline whose removal makes `((`, `))`, `$(`,
    `${` or `$[`, or puts a `#` at the join (`(\\⏎(`: bash joins and may read
    arithmetic, zsh runs subshells). Checked on the raw text, before any
    quote or comment state, so it holds whichever way a shell reads the line.
    Also fails closed on a backslash-newline right after a `$`, and on a run
    of two or more `$` right before `'` or `{` (in the raw text, and in the
    text with every backslash-newline removed):
    bash reads `$$` (the PID) and then a plain quote or brace, while this
    parser read `$` and then `$'…'` or `${…}`. (`$$"` is left alone: `$"…"`
    and `"…"` quote alike, so both readings agree, and `"…$$"` is common.)"""
    for text in (command, command.replace("\\\n", "")) if "\\\n" in command else (command,):
        m = _DOLLAR_RUN.search(text)  # on the raw text and on the text with every join removed
        if m:
            _rare("`%s` (bash reads `$$` and then a plain `%s`)" % (m.group(0), m.group(0)[-1]))
    if "\\\n" not in command:
        return
    for m in re.finditer(r"(?:\\\n)+", command):
        a, b = m.start(), m.end()
        prev = command[a - 1] if a else ""
        nxt = command[b : b + 1]
        if prev == "$":
            _rare("a backslash-newline right after `$`")
        if nxt == "#" or (prev + nxt) in _RARE_JOINS:
            _rare("a backslash-newline that joins `%s` and `%s`" % (prev, nxt))


def _prefix(s, chars):
    """Prefix counts: out[k] = number of characters of `chars` in s[:k]."""
    out, n = [0], 0
    for c in s:
        n += c in chars
        out.append(n)
    return out


_DQUOTED = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.S)


def _single_quoted(s):
    """The spans of the single-quoted strings, and of the double-quoted strings
    that hold no substitution, in `s`, when reading them is trivially safe;
    else None. Their `(`, `)` and `#` are literal in bash and zsh, but `s` must
    hold nothing that changes where a string starts or ends for some shell or
    for this scanner: a backtick, `$'`, a backslash before a quote, a heredoc
    operator, `$(`, `${` or `$[` inside double quotes, a `#` that could start a
    comment outside quotes, or an unterminated quote. Double quotes next to a
    `${` anywhere also give None: quotes in `${…}` are read differently. A
    backslash before a `"` is read in one case each: data inside single quotes,
    an escaped quote inside double quotes; outside quotes it gives None."""
    if "`" in s or "$'" in s or "<<" in s or "\\'" in s:
        return None
    brace, spans, i, n = "${" in s, [], 0, len(s)
    while i < n:
        c = s[i]
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                return None
            spans.append((i, j + 1))
            i = j + 1
            continue
        if c == '"':
            m = _DQUOTED.match(s, i)
            if not m or brace or re.search(r"\$[(\[]", m.group()):
                return None
            j = m.end() - 1
            spans.append((i, j + 1))
            i = j + 1
            continue
        if (c == "#" and (i == 0 or s[i - 1] in _WORD_START)) or s.startswith('\\"', i):
            return None
        i += 1
    return spans


def _rare_shapes(s, skip_quotes=True):
    """`_rare_shapes1` on `s` and, when `s` has a backslash-newline, on `s`
    with every backslash-newline removed (the shells join them before they
    read any of these constructs). `skip_quotes=False` for text where `'` is
    not a quote (an expanding heredoc body)."""
    _rare_shapes1(s, skip_quotes)
    if "\\\n" in s:
        _rare_shapes1(s.replace("\\\n", ""), skip_quotes)


def _rare_shapes1(s, skip_quotes=True):
    """Fail closed (RareConstruct) when `s` holds one of the constructs where
    this parser and the shells kept disagreeing in PR #74's review rounds 2-7.
    One quote-blind pass plus O(1) work per construct, so linear in `s`:

    - `$[` (old arithmetic; zsh and bash differ on `#` and quotes in it);
    - `((` or `$((` whose second `(` is not closed by a `)` that is followed
      at once by `)` (subshells for bash, arithmetic for others), and a closed
      `((…))` whose body holds a quote, a backslash, a backtick, `<<`, `$(`
      or a `#` that could start a word (`$(( #x))` is a comment for bash 3.2
      and zsh; a `$(…)` or backtick in arithmetic is not walked);
    - `${…}` whose body holds `(`, `)`, a backtick or a `#` that could start a word
      (bash 3.2 does not skip `${…}` when it matches the `)` of `$(`); a body
      with a quote, a backslash or a backtick may end elsewhere for the
      shells, so for it everything to the end of the text counts as body;
    - a `#` right after `)`, `<`, `>` or a carriage return (comment or word,
      depending on the shell and the scanner).

    Braces and parentheses are matched without regard to quotes or comments:
    that is what makes it a floor whichever way a shell reads them. The one
    exception: when `_single_quoted` finds the quoted strings safe to read, a `((`, `)#`, `>#` or `<#` inside one is literal text and skipped
    (`jq '((.a // 0) + 1)'`); `((` spans that start outside quotes are still
    matched quote-blind (zsh looks for `))` without regard to them). `${…}`
    is always checked on the raw text: quotes inside it are read differently
    in and out of double quotes (`${a['(']}`)."""
    if "$[" in s:
        _rare("`$[…]`")
    has_paren = "((" in s
    has_brace = "${" in s
    if not (has_paren or has_brace or "#" in s):
        return
    n = len(s)
    # `t` is `s` with the contents of literal quoted strings blanked out, when
    # reading them is trivially safe (`_single_quoted`); else `t` is `s`.
    spans = _single_quoted(s) if skip_quotes and ("'" in s or '"' in s) else None
    t = s
    if spans:
        parts, last = [], 0
        for a, b in spans:
            parts.append(s[last:a])
            parts.append("_" * (b - a))
            last = b
        parts.append(s[last:])
        t = "".join(parts)
    for m in re.finditer(r"[)<>\r]#", t):
        _rare("a `#` right after `%s`" % t[m.start()].replace("\r", "\\r"))
    has_paren = "((" in t
    if not (has_paren or has_brace):  # `${…}` is always checked on `s`
        return
    # Quote-blind matching of ( ) and { } in one pass each.
    pmatch, bmatch, pst, bst = {}, {}, [], []
    for i, c in enumerate(s):
        if c == "(":
            pst.append(i)
        elif c == ")":
            if pst:
                pmatch[pst.pop()] = i
        elif c == "{":
            bst.append(i)
        elif c == "}":
            if bst:
                bmatch[bst.pop()] = i
    bad = _prefix(s, "'\"\\`")
    hashes = [0]
    paren = _prefix(s, "()") if has_brace else None
    btick = _prefix(s, "`") if has_brace else None
    for i, c in enumerate(s):  # `#` that may start a word (in or out of arithmetic)
        hashes.append(hashes[-1] + (c == "#" and i > 0 and s[i - 1] in _ARITH_WORD_START))
    word_hash = [0]
    if has_brace:
        for i, c in enumerate(s):
            word_hash.append(word_hash[-1] + (c == "#" and i > 0 and s[i - 1] in _WORD_START))
    if has_paren:
        shl, dsub = [0], [0]  # number of `<<` / `$(` starting before k
        for i in range(n):
            shl.append(shl[-1] + (s[i] == "<" and s[i + 1 : i + 2] == "<"))
            dsub.append(dsub[-1] + (s[i] == "$" and s[i + 1 : i + 2] == "("))
        for m in re.finditer(r"(?=\(\()", s):
            i = m.start()
            if t[i] != "(":
                continue  # inside a literal quoted string: data in bash and zsh
            k = pmatch.get(i + 1)
            if k is None or s[k + 1 : k + 2] != ")" or pmatch.get(i) != k + 1:
                _rare("`((` not closed by `))` (subshells for some shells, arithmetic for others)")
            a, b = i + 2, k  # the body
            if bad[b] - bad[a]:
                _rare("a quote, backslash or backtick inside `((…))`")
            if hashes[b] - hashes[a]:
                _rare("a `#` inside `((…))`")
            if b - a > 1 and shl[b - 1] - shl[a]:
                _rare("`<<` inside `((…))`")
            if b - a > 1 and dsub[b - 1] - dsub[a]:
                _rare("`$(…)` inside `((…))` (its command is not read)")
    if has_brace:
        for m in re.finditer(r"\$\{", s):
            a = m.end()
            e = bmatch.get(a - 1, n)
            if bad[e] - bad[a]:
                e = n  # the shells may end it elsewhere: the rest of the text counts
            if paren[e] - paren[a]:
                _rare("`(` or `)` inside `${…}`")
            if btick[e] - btick[a]:
                _rare("a backtick inside `${…}`")
            if word_hash[e] - word_hash[a]:
                _rare("a `#` that may start a word inside `${…}`")


def _lex_spans(s, base, points, out, depth=0):
    """Run `lex` on `s` (at `base` in the outer text) and on every substitution
    in it that holds one of the sorted `points`, as `walk` would, collecting
    the comments and single-quoted strings it reads into `out`."""
    global _TRACE
    if depth > MAX_DEPTH:
        raise ParseError("nested too deep")
    saved, _TRACE = _TRACE, []
    try:
        toks = lex(s)
        spans = _TRACE
    finally:
        _TRACE = saved
    out.extend((k, base + a, base + b) for k, a, b in spans)
    for t in toks:
        if t[0] != "w":
            continue
        for sub in t[1].subs:
            a = base + getattr(sub, "off", -1)
            if a < base:
                raise ParseError("substitution without an offset")
            k = bisect.bisect_left(points, a)
            if k < len(points) and points[k] <= a + len(sub):
                _lex_spans(sub, a, points, out, depth + 1)


def _merged(iv):
    """Sorted, merged half-open intervals: (starts, ends)."""
    starts, ends = [], []
    for a, b in sorted(x for x in iv if x[0] < x[1]):
        if ends and a <= ends[-1]:
            ends[-1] = max(ends[-1], b)
        else:
            starts.append(a)
            ends.append(b)
    return starts, ends


def _inside(merged, p):
    starts, ends = merged
    k = bisect.bisect_right(starts, p) - 1
    return k >= 0 and p < ends[k]


def _check_scanner(text, joins, kept, cuts):
    """Cross-check the line scanner against `lex` on the text `lex` will read.
    Fails closed (ParseDisagreement) when
    - the scanner joined a line between `(` and `(`, or `)` and `)` (bash
      and zsh differ);
    - the scanner joined a line at a point `lex` reads inside a comment or a
      single-quoted string (the next line would vanish into it);
    - the scanner left a trailing backslash as a comment, but `lex` reads it
      as code or quotes, or left it as quoted, but `lex` reads otherwise;
    - a heredoc operator was cut where `lex` reads a comment or quotes, or
      anywhere `lex` does not read a heredoc operator (`echo "<<EOF"`)."""
    points = sorted(set(joins) | {p for p, _ in kept} | set(cuts))
    spans = []
    _lex_spans(text, 0, points, spans)
    com = [(a, b) for k, a, b in spans if k == "#"]
    sq = [(a + 1, b) for k, a, b in spans if k == "'"]
    in_sq = _merged(sq)
    in_com = _merged(com)  # [a, b): the `#` through the end of its line
    in_com_after = _merged([(a + 1, b + 1) for a, b in com])  # (a, b]: a join after the `#`
    heredoc_ops = {a for k, a, b in spans if k == "<<"}
    for q in joins:
        if text[q - 1 : q + 1] in ("((", "))"):
            # `(\⏎(`: bash joins first and may read `((` as arithmetic, zsh
            # does not join there and runs `( (…) )` as subshells. `)\⏎)` the
            # same way: `((cmd)\⏎)` is arithmetic for lex, and bash 5 and zsh
            # run cmd.
            raise ParseDisagreement("scanner/parser disagreement: a line continuation "
                                    "between `(` and `(` or `)` and `)` (arithmetic or subshells)")
        if _inside(in_com_after, q) or _inside(in_sq, q):
            raise ParseDisagreement("scanner/parser disagreement: a line continuation "
                                    "joins the next line into what the parser reads as a comment or quotes")
    for p, why in kept:
        c, qd = _inside(in_com, p), _inside(in_sq, p)
        if (why == "comment" and (not c or qd)) or (why == "quoted" and (not qd or c)) or why == "other":
            raise ParseDisagreement("scanner/parser disagreement on whether a line ending in a "
                                    "backslash continues (%s for the scanner)" % why)
    for p in cuts:
        if _inside(in_com, p) or _inside(in_sq, p) or p not in heredoc_ops:
            raise ParseDisagreement("scanner/parser disagreement: a heredoc operator the parser "
                                    "reads inside a comment or quotes, or not as an operator")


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


def _assign_val(w, m, vars_):
    """Value of the assignment word `w` (match `m`). Unquoted `x==cmd` is kept
    as an _EqWord so a later `$x` as the command word strips the `=` (#71)."""
    val = _expand(m.group(3), vars_)
    return _EqWord(val) if w.assign_eq and val.startswith("=") else val


def _eq_var(value, vars_):
    """True when `value` starts with `$name` / `${name}` and that variable was
    assigned with an unquoted `==`."""
    m = re.match(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))", value)
    return bool(m) and isinstance(vars_.get(m.group(1) or m.group(2)), _EqWord)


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


@_fail_closed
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
            val = _assign_val(words[i], m, vars_)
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
                    c.assigns[m.group(1)] = _assign_val(w, m, vars_)
                    subs.extend((s, "assign") for s in w.subs)
            rest = []
        for w in rest:  # `env T="$(…)" cmd`, `make T=$(…)`: still an assignment
            subs.extend((s, "assign" if ASSIGN.match(w.value) else "arg") for s in w.subs)
        c.argv = []
        for w in rest:
            val = _expand(w.value, vars_)
            # zsh EQUALS (#71): `=cmd` as written, or a variable assigned with an
            # unquoted `x==cmd` (zsh expands the `=` at assignment) that ends up
            # as the command word. `x='=cmd'` keeps the literal `=`.
            if w.lead_eq or (val.startswith("=") and _eq_var(w.value, vars_)):
                val = _EqWord(val)
            c.argv.append(val)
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
        if isinstance(c.argv[0], _EqWord) and len(c.argv[0]) > 1:
            c.argv[0] = str(c.argv[0])[1:]  # `=git` is `git` (#71)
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


@_fail_closed
def feed_shell_from_echo(cmds, depth=0, unparsable=None):
    """`echo 'cmd' | sh` and `printf … | bash`: the echoed text as commands.
    Text that does not parse raises ParseError (fail closed), unless
    `unparsable` is a list: then a marker is appended to it and the commands
    parsed so far are kept, so the caller can fail closed on that part alone."""
    if depth > MAX_DEPTH:
        raise ParseError("echo … | sh nested too deep")  # fail closed at the limit
    extra = []
    for c in cmds:
        if c.name in ("echo", "printf") and c.pipe_next and c.pipe_next[0].name in SHELLS:
            text = " ".join(a for a in c.argv[1:] if not (c.name == "echo" and a in ("-e", "-n")))
            try:
                inner = walk(text, depth + 1)
            except ParseError:
                if unparsable is None:
                    raise ParseError("unparsable text piped to a shell")  # fail closed
                unparsable.append(text)
                continue
            for x in inner:
                x.via.add("shell")
            extra.extend(inner)
            # the echoed text may itself pipe an echo into a shell
            extra.extend(feed_shell_from_echo(inner, depth + 1, unparsable))
    return extra


@_fail_closed
def all_commands(command):
    """walk() plus commands fed to a shell through `echo … | sh`."""
    cmds = walk(command)
    return cmds + feed_shell_from_echo(cmds)


@_fail_closed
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
