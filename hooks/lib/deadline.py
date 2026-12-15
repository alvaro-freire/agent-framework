"""Wall-clock deadline for the guard hooks (issue #81).

Claude Code treats a hook that runs past its `timeout` as a non-blocking error
and lets the tool call go ahead, so a slow guard is a fail-open. `start()` is
the first call in a guard's `main()`. It gives the guard GUARD_DEADLINE seconds
and denies (or blocks) when they run out, well under the 5 s hook timeout.

Mechanism: a forked process. The original hook process becomes the watchdog
and the only writer of stdout; the guard runs on in a forked child:

  * the watchdog reads stdin (bounded by the deadline) and forks;
  * the child gets that input as `sys.stdin`, fd 1 on /dev/null and
    `sys.stdout` captured; at exit it sends what it printed (its decision, or
    nothing for an allow) through a pipe, ended by a NUL byte;
  * the watchdog waits on the pipe until the deadline. A complete decision in
    time is copied to stdout as is (a fast allow prints nothing and logs
    nothing). Otherwise it SIGKILLs the child's process group, writes the
    expiry decision itself and logs a `deadline` event.

One process reads the pipe and one writes stdout, so stdout carries at most one
decision whichever side gets there first. The roles are this way round (the
issue sketched the child as the watchdog) so the hook process always exits 0
on a deadline: a SIGKILLed hook would be a non-blocking error, and Claude Code
ignores the JSON of one. SIGKILL also stops a long C-level call (a
backtracking regex, a glob, a blocking read on a FIFO), which a thread or
SIGALRM in the same process cannot interrupt, and no `except Exception` in a
guard can swallow it.
"""

import atexit
import io
import json
import os
import select
import signal
import sys
import time

GUARD_DEADLINE = 3.0  # seconds; the hooks run with "timeout": 5 (README § Install)
END = b"\0"  # json.dumps escapes NUL, so it can't occur inside a decision
EXPIRE_BUDGET = 0.5  # for on_expire() and the log write, after the deadline
REASON = ("{hook}: guard deadline reached; command denied to fail closed. "
          "Split or shorten the command.")


def default_log():
    return os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG") or os.path.join(
        os.path.expanduser("~"), ".claude", "hook-observe.jsonl")


def deny_pretooluse(hook):
    """The default expiry decision: a PreToolUse deny."""
    def payload(data):
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": REASON.format(hook=hook),
        }}
    return payload


def _read_stdin(deadline):
    chunks = []
    fd = sys.stdin.fileno()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            return None
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def _reap(pid, until):
    """Exit status of the child once it ends, or None if it outlives `until`."""
    while True:
        try:
            done, status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return 0
        if done:
            return os.waitstatus_to_exitcode(status)
        if time.monotonic() >= until:
            return None
        time.sleep(0.002)


def _kill(pid):
    for kill in (lambda: os.killpg(pid, signal.SIGKILL), lambda: os.kill(pid, signal.SIGKILL)):
        try:
            kill()
        except OSError:
            pass
    _reap(pid, time.monotonic() + 0.5)


class _Budget(Exception):
    pass


def _on_alarm(signum, frame):
    raise _Budget()


def _expire(hook, raw, on_expire, log_path, seconds):
    """Write the expiry decision and log a `deadline` event. Never returns."""
    try:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.setitimer(signal.ITIMER_REAL, EXPIRE_BUDGET)
    except (OSError, ValueError):
        pass
    data, payload = {}, None
    try:
        data = json.loads(raw or b"{}")
        data = data if isinstance(data, dict) else {}
    except BaseException:
        data = {}
    try:
        payload = on_expire(data)
    except BaseException:
        pre = data.get("hook_event_name") in (None, "PreToolUse")
        payload = deny_pretooluse(hook)(data) if pre else None
    if payload:
        try:
            _write_all(1, (json.dumps(payload) + "\n").encode())
        except OSError:
            pass
    try:
        inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        what = inp.get("command") or inp.get("file_path") or inp.get("description") or ""
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "hook": hook,
            "event": "deadline",
            "session": data.get("session_id"),
            "hook_event": data.get("hook_event_name"),
            "tool": data.get("tool_name"),
            "command": str(what)[:300],
            "seconds": seconds,
            "effect": "deny" if payload else "observe",
        }
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        # O_NONBLOCK: a FIFO at the log path must not hold the hook past its timeout.
        fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK, 0o644)
        try:
            _write_all(fd, (json.dumps(rec, ensure_ascii=False) + "\n").encode())
        finally:
            os.close(fd)
    except BaseException:
        pass
    os._exit(0)


def start(hook, log_path=None, on_expire=None, seconds=GUARD_DEADLINE):
    """Put the rest of the hook under a wall-clock deadline.

    Returns only in the forked child, which carries on with the guard as
    before: it reads its input from `sys.stdin` and prints its decision to
    `sys.stdout`. `on_expire(data)` builds the decision written when the
    deadline passes (None: write nothing, only log); the default is a
    PreToolUse deny. If fork fails, the guard runs on without a deadline.
    """
    deadline = time.monotonic() + seconds
    log_path = log_path or default_log()
    expire = on_expire or deny_pretooluse(hook)
    try:
        raw = _read_stdin(deadline)
    except (OSError, ValueError):
        return  # no usable stdin: the guard reads it as before
    if raw is None:
        _expire(hook, b"", expire, log_path, seconds)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        r, w = os.pipe()
        pid = os.fork()
    except OSError:
        sys.stdin = io.StringIO(raw.decode("utf-8", "replace"))
        return
    if pid == 0:
        _child(raw, r, w, seconds)
        return
    os.close(w)
    try:
        os.setpgid(pid, pid)  # also set in the child; whichever runs first
    except OSError:
        pass
    got = bytearray()
    complete = False
    while not complete:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            ready, _, _ = select.select([r], [], [], left)
        except InterruptedError:
            continue
        if not ready:
            break
        chunk = os.read(r, 1 << 16)
        if not chunk:
            break  # the child ended without a decision (a crash): no output
        got += chunk
        complete = got.endswith(END)
    if not complete and time.monotonic() >= deadline:
        _kill(pid)
        _expire(hook, raw, expire, log_path, seconds)
    if complete and len(got) > 1:
        try:
            _write_all(1, bytes(got[:-1]))
        except OSError:
            pass
    code = _reap(pid, time.monotonic() + EXPIRE_BUDGET)
    if code is None:
        _kill(pid)
        code = 0
    os._exit(code if 0 <= code < 256 else 1)


def _child(raw, r, w, seconds):
    os.close(r)
    try:
        os.setpgid(0, 0)  # the watchdog kills the whole group (git, kubectl, …)
    except OSError:
        pass
    # Backstop if the watchdog itself is gone: the default action ends the
    # process even inside a C call.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, seconds + 2)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    sys.stdin = io.StringIO(raw.decode("utf-8", "replace"))
    out = io.StringIO()
    sys.stdout = out

    def send():
        try:
            _write_all(w, out.getvalue().encode() + END)
            os.close(w)
        except OSError:
            pass

    atexit.register(send)
