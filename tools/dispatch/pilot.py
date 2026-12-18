#!/usr/bin/env python3
"""Private feasibility pilot. Never launches tasks or obtains proposals."""
import argparse
from collections import Counter
import fcntl
import hashlib
import os
from pathlib import Path
import re
import runpy
import secrets
import stat
import sys
import time

replay = runpy.run_path(str(Path(__file__).resolve().with_name("replay")))
require, fields, digest = (replay[k] for k in ("require", "fields", "digest"))
read, publish, private = (replay[k] for k in ("read", "publish", "private"))
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, AttributeError, OverflowError)
LIMIT = 30
HORIZON = 14 * 86400
LOCAL = dict(tier="normal", effort="medium")
ELIGIBLE = dict(role="implement", risk="small", scope="single", complexity="routine",
                pinned=False, comparable_checks=True, automated_checks=True, sensitive=False, security=False,
                production=False, infrastructure=False, prelaunch=True)
STOPS = ("guard", "budget", "quality", "integrity", "manual")
FALLBACKS = ("unavailable", "blocked", "capacity", "stopped", "failed")


def task_hash(key):
    require(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:%-]{0,255}", key))
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def safe(action):
    fields(action, "tier", "effort")
    return action["tier"] in ("normal", "small") and action["effort"] in ("low", "medium")


def evidence(root):
    report = replay["summary"](root)
    require(report["complete"] and report["ready"])
    cases = replay["load"](root)["manifest"]["cases"]
    require(all(c["local"] == LOCAL for c in cases))

    def rank(policy):
        totals = report["totals"][policy]
        return (-totals["quality"], totals["tokens"], totals["elapsed_ms"], policy)

    eligible = report["eligible_actions"]
    winner = min((p for p in eligible if all(map(safe, eligible[p]))), key=rank)
    return dict(evidence=report["evidence"], versions=report["versions"], policy=winner,
                actions=eligible[winner], limit=LIMIT, horizon=HORIZON)


def init(directory, source):
    expected = evidence(source)
    private(directory.parent, stat.S_ISDIR)
    directory.mkdir(mode=0o700)
    snapshot = directory / "replay"
    snapshot.mkdir(mode=0o700)
    for name in ("study", "results", "grades"):
        publish(snapshot / name, read(source / name))
    require(evidence(snapshot) == expected)
    config = dict(expected, seed=secrets.token_hex(32), started=int(time.time()))
    (directory / "events").mkdir(mode=0o700)
    publish(directory / "head", dict(count=0, digest=digest(config)))
    publish(directory / "config", config)
    return dict(study=digest(config), **expected)


def assignment(config, key, proposal):
    policy = config["policy"]
    fields(proposal, "eligibility", "versions", "local", policy)
    require(digest(proposal["eligibility"]) == digest(ELIGIBLE))
    require(proposal["versions"] == config["versions"] and proposal["local"] == LOCAL)
    challenger = proposal[policy]
    require(challenger == LOCAL or challenger in config["actions"])
    bucket = int(digest([config["seed"], key]), 16) % 100
    if bucket < 70:
        arm, chance, chosen = "local", 70, LOCAL
    elif bucket < 90:
        arm, chance, chosen = policy, 20, challenger
    else:
        arm, chance, chosen = "explore", 10, LOCAL if bucket < 95 else challenger
    propensity = 100 if challenger == LOCAL else (75 if chosen == LOCAL else 25)
    return dict(arm=arm, arm_pct=chance, action=chosen, propensity_pct=propensity,
                candidates=[LOCAL] if challenger == LOCAL else [LOCAL, challenger])


def apply(config, state, event):
    fields(event, "at", "kind", "task", "data", "previous")
    require(event["previous"] == state["head"])
    now, key, data, kind = (event[k] for k in ("at", "task", "data", "kind"))
    require(type(now) is int and now >= state["last"])
    tasks = state["tasks"]
    if kind == "stop":
        require(key is None and data in STOPS and not state["stop"])
        state["stop"] = data
    elif kind == "enroll":
        replay["hex_id"](key, 32)
        require(not state["stop"] and now < config["started"] + HORIZON)
        require(key not in tasks and len(tasks) < LIMIT)
        fields(data, "proposal", "assignment")
        require(data["assignment"] == assignment(config, key, data["proposal"]))
        tasks[key] = dict(data, attempts=[], result=None)
    else:
        task = tasks[key]
        require(task["result"] is None)
        if kind == "attempt":
            fields(data, "actual", "fallback", "request")
            if data["actual"] is None:
                require(data["request"] is None and data["fallback"] in FALLBACKS)
            else:
                replay["hex_id"](data["request"], 32)
                require(data["request"] not in state["requests"])
                require(safe(data["actual"]))
                if data["actual"] != task["assignment"]["action"]:
                    require(data["actual"] == LOCAL and data["fallback"] in FALLBACKS)
                else:
                    require(data["fallback"] is None or data["fallback"] in FALLBACKS)
                state["requests"].add(data["request"])
            task["attempts"].append(data)
        elif kind == "outcome":
            fields(data, "result", "incident", "tokens", "elapsed_ms")
            require(data["result"] in ("first_pass", "rework", "failed", "blocked"))
            require(data["incident"] is None or data["incident"] in STOPS)
            launched = any(a["actual"] for a in task["attempts"])
            require(task["attempts"] and launched == (data["result"] != "blocked"))
            for metric in ("tokens", "elapsed_ms"):
                value = data[metric]
                require(value is None or (type(value) is int and 0 < value < 2**63 and launched))
            task["result"] = data
            if data["incident"] or data["result"] == "failed":
                state["stop"] = state["stop"] or data["incident"] or "quality"
        else:
            raise ValueError
    state.update(head=digest(event), last=now)


def report(config, state, now):
    arms = {p: Counter(enrolled=0, pending=0, attempts=0, adherent=0, fallback=0, unobserved=0)
            for p in ("local", config["policy"], "explore")}
    for task in state["tasks"].values():
        counts = arms[task["assignment"]["arm"]]
        counts["enrolled"] += 1
        counts["attempts"] += len(task["attempts"])
        if not task["attempts"]:
            counts["unobserved"] += 1
        elif any(a["fallback"] for a in task["attempts"]):
            counts["fallback"] += 1
        else:
            counts["adherent"] += 1
        outcome = task["result"]
        if not outcome:
            counts["pending"] += 1
            continue
        counts[outcome["result"]] += 1
        for metric in ("tokens", "elapsed_ms"):
            if outcome[metric] is not None:
                counts[metric] += outcome[metric]
                counts[metric + "_known"] += 1
    return dict(study=digest(config), head=state["head"], policy=config["policy"], stop=state["stop"],
                expired=now >= config["started"] + HORIZON, full=len(state["tasks"]) >= LIMIT,
                intention_to_treat=arms, feasibility_only=True)


def append(events, index, event):
    # Advance a separate receipt first. An interrupted append must fail closed.
    root = events.parent
    publish(root / "next", dict(count=index + 1, digest=digest(event)))
    os.replace(root / "next", root / "head")
    publish(events / f"{index:08d}", event)


def run(directory, command, key=None, data=None):
    private(directory.parent, stat.S_ISDIR)
    private(directory, stat.S_ISDIR)
    private(directory / "config", stat.S_ISREG)
    events = directory / "events"
    private(events, stat.S_ISDIR)
    with (directory / "config").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH if command in ("select", "report") else fcntl.LOCK_EX)
        config = read(directory / "config")
        replay["hex_id"](config["seed"])
        require(type(config["started"]) is int and config["started"] > 0)
        require(config == dict(evidence(directory / "replay"), seed=config["seed"], started=config["started"]))
        state = dict(tasks={}, stop=None, last=config["started"], head=digest(config), requests=set())
        files = sorted(events.iterdir())
        for index, path in enumerate(files):
            require(path.name == f"{index:08d}")
            apply(config, state, read(path))
        require(not (directory / "next").exists())
        require(digest(read(directory / "head")) == digest(dict(count=len(files), digest=state["head"])))
        now = int(time.time())
        require(now >= state["last"])
        if command == "report":
            return report(config, state, now)
        hashed = task_hash(key) if key is not None else None
        stop = dict(at=now, kind="stop", task=None, data="integrity", previous=state["head"])
        if command in ("select", "enroll"):
            require(not state["stop"] and now < config["started"] + HORIZON)
            existing = state["tasks"].get(hashed)
            if command == "select":
                require(existing and existing["result"] is None)
                return dict(existing["assignment"]["action"], study=digest(config))
            if existing:
                require(existing["result"] is None)
                if digest(data) != digest(existing["proposal"]):
                    append(events, len(files), stop)
                    raise ValueError
                return existing["assignment"]
            data = dict(proposal=data, assignment=assignment(config, hashed, data))
        event = dict(at=now, kind=command, task=hashed, data=data, previous=state["head"])
        try:
            apply(config, state, event)
        except ERRORS:
            if command in ("attempt", "outcome") and not state["stop"]:
                append(events, len(files), stop)
            raise
        append(events, len(files), event)
        return data["assignment"] if command == "enroll" else report(config, state, now)


def select(directory: Path, key: str) -> dict:
    try:
        return run(directory, "select", key)
    except ERRORS:
        raise ValueError("pilot unavailable") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("init").add_argument("source", type=Path)
    for name in ("enroll", "attempt", "outcome"):
        subs.add_parser(name).add_argument("key")
    subs.add_parser("stop").add_argument("reason", choices=STOPS)
    subs.add_parser("report")
    args = parser.parse_args()
    directory = Path.home() / ".claude/dispatch/pilot"
    if args.command == "init":
        result = init(directory, args.source)
    else:
        key = getattr(args, "key", None)
        data = replay["parse"](sys.stdin.buffer.read()) if key else getattr(args, "reason", None)
        result = run(directory, args.command, key, data)
    print(replay["encode"](result).decode())


if __name__ == "__main__":
    try:
        main()
    except ERRORS:
        sys.exit("Pilot unavailable, ineligible or inconsistent. Retain local routing.")
