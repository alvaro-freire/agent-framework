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
  * the watchdog waits on the pipe until the deadline. A complete reply from
    a child that exited 0, holding nothing (an allow) or one JSON object, is
    copied to stdout as is (a fast allow prints nothing and logs nothing).
    Otherwise it SIGKILLs the child's process group, writes the fallback
    decision itself and logs a `deadline` event (`why`: deadline, setup or
    reply). Fail closed throughout: a watchdog that can't start, or a child
    that crashes, exits early or prints anything but one JSON object, gets
    the same fallback as a deadline.

The fallback (`on_expire(data, why)`) must be pure: no I/O, so it can't run
out of time itself. A guard that needs config for it reads it before start().
A guard whose helper import or start() fails denies on its own (issue #81).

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
REAP_BUDGET = 0.5  # for the child to exit once it has sent its reply
WHY = {
    "deadline": "guard deadline reached",
    "setup": "guard watchdog could not start",
    "reply": "guard ended without a valid decision",
    "watchdog": "guard watchdog failed",
}
REASON = "{hook}: {what}; command denied to fail closed. Split or shorten the command."


def default_log():
    return os.environ.get("AGENT_FRAMEWORK_OBSERVE_LOG") or os.path.join(
        os.path.expanduser("~"), ".claude", "hook-observe.jsonl")


def reason(hook, why="deadline"):
    return REASON.format(hook=hook, what=WHY.get(why, WHY["deadline"]))


def deny_pretooluse(hook):
    """The default fallback: a PreToolUse deny."""
    def payload(data, why="deadline"):
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason(hook, why),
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
            return None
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


def _valid(out):
    """The child's stdout is an allow (nothing) or exactly one JSON object."""
    text = out.decode("utf-8", "replace").strip()
    if not text:
        return True
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:  # two objects, a partial write or anything else
        return False


def _fallback(hook, raw, on_expire, log_path, seconds, why):
    """Write the fallback decision, log a `deadline` event, exit 0. Never returns."""
    data = payload = None
    try:
        data = json.loads(raw or b"{}")
    except BaseException:
        pass
    data = data if isinstance(data, dict) else {}
    try:
        payload = on_expire(data, why)
    except BaseException:
        pre = data.get("hook_event_name") in (None, "PreToolUse")
        payload = deny_pretooluse(hook)(data, why) if pre else None
    try:
        if payload:
            _write_all(1, (json.dumps(payload) + "\n").encode())
    except BaseException:
        pass
    try:
        inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        what = inp.get("command") or inp.get("file_path") or inp.get("description") or ""
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "hook": hook,
            "event": "deadline",
            "why": why,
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


def start(hook, log_path=None, on_expire=None, seconds=GUARD_DEADLINE, events=None):
    """Put the rest of the hook under a wall-clock deadline.

    Returns only in the forked child, which carries on with the guard as
    before: it reads its input from `sys.stdin` and prints its decision to
    `sys.stdout`. The decision must go through `sys.stdout` as it is at
    return: fd 1, `sys.__stdout__` or a `sys.stdout` the guard reassigns do
    not reach the watchdog, so the call would be an allow
    (tests/test_deadline.py greps the guards for these).

    `on_expire(data, why)` builds the fallback decision (None: write nothing,
    only log); the default is a PreToolUse deny. It must do no I/O. `data` is
    {} when stdin never arrived. With `events`, an input whose
    `hook_event_name` is another event runs on in this process without a
    deadline (bookkeeping a kill would cut short).
    """
    deadline = time.monotonic() + seconds
    log_path = log_path or default_log()
    expire = on_expire or deny_pretooluse(hook)
    r = w = None
    raw = b""
    try:
        got_in = _read_stdin(deadline)
        if got_in is None:
            _fallback(hook, b"", expire, log_path, seconds, "deadline")
        raw = got_in
        if events is not None:
            try:
                event = json.loads(raw).get("hook_event_name")
            except Exception:
                event = None
            if event is not None and event not in events:
                sys.stdin = io.StringIO(raw.decode("utf-8", "replace"))
                return
        sys.stdout.flush()
        sys.stderr.flush()
        r, w = os.pipe()
        pid = os.fork()
    except Exception:
        for fd in (r, w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        _fallback(hook, raw, expire, log_path, seconds, "setup")
    if pid == 0:
        try:
            _child(raw, r, w, seconds)
        except BaseException:  # never let the guard's own fallback write too
            os._exit(1)  # no reply: the watchdog denies
        return
    try:
        _watch(hook, raw, expire, log_path, seconds, deadline, pid, r, w)
    except BaseException:  # the watchdog itself failed: still one decision
        try:
            _kill(pid)
        except BaseException:
            pass
        _fallback(hook, raw, expire, log_path, seconds, "watchdog")


def _watch(hook, raw, expire, log_path, seconds, deadline, pid, r, w):
    """The parent side: wait for the child's reply, then exit. Never returns."""
    os.close(w)
    try:
        os.setpgid(pid, pid)  # also set in the child; whichever runs first
    except OSError:
        pass
    got = bytearray()
    eof = False
    while not eof:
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
        eof = not chunk
        got += chunk
    if not eof:
        _kill(pid)
        _fallback(hook, raw, expire, log_path, seconds, "deadline")
    code = _reap(pid, min(deadline, time.monotonic() + REAP_BUDGET))
    if code is None:
        _kill(pid)
        why = "deadline" if time.monotonic() >= deadline else "reply"
        _fallback(hook, raw, expire, log_path, seconds, why)
    out = bytes(got[:-1])
    if code != 0 or not got.endswith(END) or END in out or not _valid(out):
        _fallback(hook, raw, expire, log_path, seconds, "reply")
    try:
        _write_all(1, out)
    except OSError:
        pass
    os._exit(0)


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
