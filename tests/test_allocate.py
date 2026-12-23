"""Offline allocation tests. All providers and T3 data are synthetic."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/dispatch/allocate"


class Allocate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name)
        self.pool = home / ".claude/dispatch/pool.json"
        self.pool.parent.mkdir(mode=0o700, parents=True)
        self.pool.write_text(json.dumps({"instances": [
            dict(id="codex_private", vendor="codex", slots=3),
            dict(id="claudeAgent_2", vendor="claude", slots=3)]}))
        self.pool.chmod(0o600)
        self.source = home / ".t3/userdata/statev2.sqlite"
        self.source.parent.mkdir(parents=True)
        self.sql(self.source, """
            CREATE TABLE orchestration_v2_projection_runs(provider_instance_id,status);
            CREATE TABLE orchestration_v2_projection_subagents(provider_instance_id,status,origin);
        """)
        self.state = self.pool.with_name("shadow.sqlite3")

    def sql(self, path, sql):
        db = sqlite3.connect(path)
        try:
            db.executescript(sql)
        finally:
            db.close()

    def cli(self, *args):
        return json.loads(subprocess.check_output([sys.executable, "-IB", TOOL, *args], env=self.env))

    def shadow(self, command="report", **data):
        return json.loads(subprocess.check_output([sys.executable, "-IB", TOOL.with_name("shadow"), command],
                                                  input=json.dumps(data).encode(), env=self.env))

    def test_coordination_and_implementer_alias(self):
        for role in ("pm", "director", "implementer"):
            self.assertEqual(self.cli(role, role, "--vendor", "claude")["reason"], "missing-risk")
            self.assertEqual(self.cli(role, role, "--risk", "risky")["action"], "manual")
            response = self.cli(role, role, "--risk", "small", "--vendor", "claude")
            if role == "implementer":
                self.assertEqual(self.cli("implement", role, "--risk", "small")["action"], "join")
            else:
                self.assertEqual((response["tier"], response["alias"]), ("top", "architect"))
            self.assertEqual(response["target"]["options"], {"effort":"medium"})
            self.cli("release", response["lease"])
        self.assertCountEqual([c["role"] for c in self.shadow()["coverage"]], ["pm","director","implement"])

    def test_scoped_risky_launch(self):
        for role, mode, native, isolation in [
                ("pm", "coordination", "general", "shared"),
                ("implementer", "isolated", "implementation", "worktree"),
                ("debug", "read-only", "research", "shared"),
                ("design", "read-only", "research", "shared"),
                ("extract", "read-only", "research", "shared")]:
            args = [role, role, "--risk", "risky", "--work-mode", mode]
            self.assertEqual(self.cli(*args)["action"], "manual")
            def launch(*extra):
                return self.sampled(*args, *extra, "--catalog", catalog={
                    "codex_private": dict(top="T", normal="N", small="S")})
            row = launch("--instance", "codex_private")
            self.assertEqual(row["action"], "spawn")
            self.assertEqual(row["launch"], dict(role=native, isolation=isolation, target=row["target"]))
            self.assertEqual(set(row["target"]), {"providerInstanceId", "model", "options"})
            self.assertEqual(row["constraints"], dict(
                work_mode=mode, risk="risky", grants_permissions=False, required_reviews=2,
                fresh_context=True, read_only=mode=="read-only", coordination_only=mode=="coordination"))
            self.assertEqual(launch()["action"], "join")
            args[3] = "small"
            self.assertEqual(launch()["reason"], "existing-lease")
            del args[-2:]
            self.assertEqual(launch()["reason"], "existing-lease")
            args[3:] = ["risky", "--work-mode", mode]
            self.assertEqual(launch("--vendor", "claude")["action"], "manual")
            self.assertEqual(launch("--warm", "--instance", "codex_private")["action"], "manual")
            self.cli("release", row["lease"])

    def test_scope_cannot_override_role_or_capacity(self):
        self.resources()
        catalog = {"codex_private": {"top": "T", "normal": "N"}}
        for role, mode in [("director", "coordination"), ("pm", "isolated"),
                           ("implement", "read-only"), ("review", "read-only")]:
            result = self.sampled(role, "job", "--risk", "risky", "--work-mode", mode,
                                  "--catalog", catalog=catalog)
            self.assertEqual(result["reason"], "incompatible-work-mode")
        result = self.sampled("implement", "job", "--risk", "risky", "--work-mode", "isolated",
                              "--catalog", cpu=98, catalog=catalog)
        self.assertEqual(result["action"], "queue")
        self.assertNotIn("launch", result)

    def test_coverage_counts_and_redaction(self):
        self.cli("private-role", "private", "--risk", "small")
        self.cli("pm", "private")
        self.cli("pm", "private", "--risk", "invalid")
        self.cli("extract", "private", "--risk", "small", "--available", "absent")
        for i in range(3):
            result = self.cli("implementer", "private", "--risk", "small")
            self.cli("release", result["lease"])
            self.cli("release", result["lease"])
            if i == 0:
                for _ in range(2):
                    self.shadow("skip", request_id=result["request_id"], reason="unambiguous")
            if i == 1:
                self.shadow("request", request_id=result["request_id"], role="implement", risk="small",
                            scope="single", complexity="routine", parent=dict(tier="normal", effort="medium"))
        report = self.shadow()
        self.assertCountEqual([row["status"] for row in report["coverage"]],
                              ["requested", "unsampled", "skip:unambiguous"])
        self.assertCountEqual([(r["role"],r["action"],r["reason"],r["count"]) for r in report["allocations"]],
            [("unknown","manual","unsupported-role",1), ("pm","manual","missing-risk",1),
             ("pm","manual","invalid-arguments",1), ("extract","queue","",1),
             ("implement","spawn","candidate",3), ("release","released","",3),
             ("release","release-failed","",3)])
        data = self.pool.with_name("decisions.sqlite3").read_bytes()
        for value in ("private", result["request_id"], result["lease"]):
            self.assertNotIn(value.encode(), data)

    def test_observation_failure_cannot_change_release(self):
        self.pool.with_name("decisions.sqlite3").mkdir()
        spawn = self.cli("implement", "job", "--risk", "small")
        self.assertNotIn("request_id", spawn)
        lease = spawn["lease"]
        self.assertTrue(self.cli("release", lease)["released"])

    def test_raw_catalog_diagnostics_are_private(self):
        raw = [{"providerInstanceId":"private", "driverKind":"private", "models":[{"id":"private"}]}]
        for data, reason in [
                (json.dumps({"providers":raw}), "raw-provider-catalog"),
                (json.dumps(raw), "raw-provider-catalog"),
                (json.dumps({"result":{"providers":raw}}), "raw-provider-catalog"),
                (" ", "empty-catalog"), ("private", "invalid-catalog-json"),
                ('{"private":{"top":["private"]}}', "invalid-tier-map"),
                ('{"private":{"unknown":"private"}}', "invalid-tier-map")]:
            result = subprocess.run([sys.executable, "-IB", TOOL, "design", "private",
                                     "--risk", "small", "--catalog"], text=True,
                                    input=data, capture_output=True, env=self.env, check=True)
            self.assertNotIn("private", result.stdout + result.stderr)
            row = json.loads(result.stdout)
            self.assertEqual((row["action"], row["reason"]), ("manual", reason))
            self.assertIn('{"INSTANCE_ID":{"small":"LIVE_ID","normal":"LIVE_ID","top":"LIVE_ID"}}', row["hint"])
        self.assertNotIn("private", json.dumps(self.shadow()))
        self.assertFalse(self.state.exists())

    def test_risky_review_and_pinned_pm(self):
        for role, risk, flags in [
                ("review", "risky", ["--slot","primary","--author","codex","--fresh","--head","B"*40]),
                ("pm", "small", ["--instance","codex_private"])]:
            row = self.cli(role, role, "--risk", risk, *flags)
            self.assertNotIn("request_id", self.cli(role, role, "--risk", risk, *flags))
            self.cli("release", row["lease"])
            sample = dict(request_id=row["request_id"], role=role, risk=risk, scope="single",
                          complexity="routine", parent=dict(tier="top", effort="medium"))
            for override in [dict(role="design"), dict(risk="small" if risk=="risky" else "risky")]:
                with self.assertRaises(subprocess.CalledProcessError):
                    self.shadow("request", **dict(sample, **override))
            self.shadow("request", **sample)
            self.shadow("outcome", request_id=row["request_id"], result="rework")
        self.assertEqual(self.shadow()["by_source"]["parent"]["agree"]["rework"], 2)
        path = self.pool.with_name("decisions.sqlite3")
        self.assertNotIn(b"B"*40, path.read_bytes())
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        self.assertCountEqual(db.execute("SELECT role,head_hash,slot FROM candidates").fetchall(),
                              [("review", hashlib.sha256(b"b"*40).hexdigest()[:32], "primary"),
                               ("pm", None, None)])

    def test_live_catalog(self):
        def choose(data):
            return json.loads(subprocess.check_output([sys.executable, "-IB", TOOL, "design", "a",
                "--risk", "small", "--catalog"], input=json.dumps(data).encode(), env=self.env))
        self.assertEqual(choose(None)["action"], "manual")
        self.assertEqual(choose({})["action"], "queue")
        for extra in ({}, {"codex_private":{"top":"live-choice"}}):
            row = choose({"private-unknown":{"top":"private-model"}, **extra})
            self.assertEqual((row["action"], row["reason"]), ("manual", "unknown-catalog-instance"))
            self.assertIn("INSTANCE_ID", row["hint"])
            self.assertNotIn("private", json.dumps(row))
        self.assertEqual(choose({"codex_private":{"small":"other"}})["action"], "queue")
        route = choose({"codex_private":{"top":"live-choice"}})
        self.assertEqual(route["target"]["model"], "live-choice")
        implementation = self.sampled("implement", "small", "--risk", "small", "--catalog",
                                      catalog={"codex_private": {"normal": "N"}})
        self.assertEqual(implementation["launch"]["isolation"], "worktree")
        self.assertNotIn(b"live-choice", self.state.read_bytes())
        decisions = self.state.with_name("decisions.sqlite3")
        self.assertNotIn(b"live-choice", decisions.read_bytes())
        db = sqlite3.connect(decisions)
        self.addCleanup(db.close)
        def digest(value):
            return hashlib.sha256(value.encode()).hexdigest()[:32]
        self.assertEqual(db.execute("SELECT * FROM launch_choices WHERE id=?",
                                    (digest(route["request_id"]),)).fetchone(),
                         (digest(route["request_id"]), digest("codex_private"),
                          digest("live-choice"), "top", "medium", "codex", 0, 0, "pool_balance", None, None))

    def test_bounded_escalation(self):
        catalog = {"codex_private": {"top": "T", "normal": "N"}}

        def choose(role, *flags):
            return self.sampled(role, "case", "--risk", "small", *flags, "--catalog", catalog=catalog)

        high = ["--escalate", "concurrency"]
        for role in ("implement", "pm", "director", "extract", "review", "release"):
            self.assertEqual(choose(role, *high)["action"], "manual")
        self.assertEqual(choose("debug", *high, "--effort-pin", "medium")["reason"], "pin-conflict")
        self.assertEqual(choose("design", "--effort-pin", "high")["reason"], "pin-conflict")
        self.assertEqual(choose("debug", *high, "--warm")["action"], "manual")
        self.assertEqual(choose("design", "--escalate", "private")["action"], "manual")
        self.assertEqual(self.cli("debug", "case", "--risk", "small", *high)["action"], "manual")
        for role in ("debug", "design"):
            route = choose(role, *high, "--effort-pin", "high")
            self.assertEqual(route["launch"]["target"]["options"], {"reasoningEffort": "high"})
            self.assertEqual(route["constraints"]["required_brief_prefix"], "Effort: high because ")
            self.assertTrue(route["constraints"]["fresh_context"])
            self.assertEqual(choose(role, *high)["action"], "join")
            self.assertEqual(choose(role)["reason"], "existing-lease")
            self.assertEqual(choose(role, "--escalate", "architecture")["reason"], "existing-lease")
            self.cli("release", route["lease"])
        flags = ["--author", "claude", "--fresh", "--slot", "primary", "--head", "a" * 40]
        self.assertEqual(choose("review", *flags, *high)["action"], "manual")
        self.assertEqual(choose("debug", *high, "--security-review")["action"], "manual")
        route = choose("review", *flags, *high, "--security-review")
        self.assertEqual(route["target"]["options"], {"reasoningEffort": "high"})
        db = sqlite3.connect(self.state.with_name("decisions.sqlite3"))
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT DISTINCT effort,escalation FROM launch_choices").fetchall(),
                         [("high", "concurrency")])

    def test_duplicate_constraints_never_claim(self):
        for flag, first, last in [
            ("risk", "risky", "small"), ("instance", "claudeAgent_2", "codex_private"),
            ("vendor", "claude", "codex"), ("head", "a"*40, "b"*40),
            ("author", "claude", "codex"), ("slot", "primary", "adversarial")]:
            with self.subTest(flag=flag):
                review = flag in ("author", "slot")
                opts = ["review" if review else "implement", flag]
                if review:
                    opts += ["--fresh", "--head", "a"*40]
                    opts += ["--author", "codex"] if flag == "slot" else ["--slot", "primary"]
                if flag != "risk":
                    opts += ["--risk", "risky" if review else "small"]
                result = self.cli(*opts, "--"+flag, first, "--"+flag+"="+last)
                self.assertEqual(result["action"], "manual")
        payload = '{"codex_private":{"normal":"first","normal":"second"}}'
        cmd = [sys.executable, "-IB", TOOL, "implement", "cat", "--risk", "small", "--catalog"]
        result = subprocess.check_output(cmd, input=payload.encode(), env=self.env)
        self.assertEqual(json.loads(result)["action"], "manual")
        self.pool.write_text('{"instances":[],' + self.pool.read_text()[1:])
        self.assertEqual(self.cli("implement","pool","--risk","small")["action"], "manual")
        db = sqlite3.connect(self.state)
        self.addCleanup(db.close)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='leases'").fetchone():
            self.assertEqual(db.execute("SELECT count(*) FROM leases").fetchone(), (0,))

    def test_option_looking_values_and_redaction(self):
        for args in (["--risk", "--vendor", "codex"], ["--", "--risk=small"],
                     ["--risk", "small", "--fresh", "--fresh"], ["--risk", "private"]):
            result = subprocess.run([sys.executable, "-IB", TOOL, "design", "private", *args],
                                    env=self.env, capture_output=True, check=True)
            self.assertNotIn(b"private", result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["action"], "manual")
        route = self.cli("--available", "codex_private", "--available=claudeAgent_2",
                         "--risk=small", "design", "--", "--risk=risky")
        self.assertEqual(route["action"], "spawn")

    def test_legacy_lease_schema(self):
        self.sql(self.state, """CREATE TABLE leases(work TEXT PRIMARY KEY, token TEXT UNIQUE,
            instance TEXT, vendor TEXT, expires INTEGER)""")
        args = ["design", "task", "--risk", "small"]
        response = self.cli(*args)
        self.assertEqual(self.cli(*args)["action"], "join")
        self.assertTrue(self.cli("release", response["lease"])["released"])

    def test_inflight_conflicts_cannot_retry_or_rebind(self):
        def choose(*flags, model="live-choice"):
            cmd = [sys.executable, "-IB", TOOL, "implement", "same", "--risk", "small",
                   "--catalog", *flags]
            data = {"codex_private":{"normal":model}, "claudeAgent_2":{"normal":"alternative"}}
            return json.loads(subprocess.check_output(cmd, input=json.dumps(data).encode(), env=self.env))
        first = choose()
        self.assertEqual(first["vendor"], "codex")
        self.assertEqual(choose()["action"], "join")
        for r in [choose("--instance", "claudeAgent_2"),
                  choose("--vendor", "claude"), choose("--available", "claudeAgent_2"),
                  choose(model="other")]:
            self.assertEqual(r, {"action":"manual", "reason":"existing-lease"})
        self.assertTrue(self.cli("release", first["lease"])["released"])
        self.assertEqual(choose("--instance", "codex_private", "--retry")["action"], "manual")
        self.assertEqual(choose("--instance", "codex_private")["action"], "spawn")

    def test_review_edges_and_missing_instance(self):
        opts = ["review", "pr", "--author", "cursor", "--fresh", "--risk", "small"]
        self.assertEqual(self.cli(*opts, "--slot", "adversarial", "--head", "A"*64)["action"],
                         "manual")
        primary = opts + ["--slot", "primary", "--head"]
        self.assertEqual(self.cli(*primary, "A"*64)["vendor"], "codex")
        self.assertEqual(self.cli(*primary, "a"*64)["action"], "join")
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES(NULL,'running')")
        self.assertEqual(self.cli("implement","safe","--risk","small")["action"], "manual")

    def test_safety_and_pins(self):
        for args, action in [
            (["status", "a"], "tool"), (["news", "a", "--risk", "small"], "manual"),
            (["extract","a","--risk","small","--instance",""], "manual"),
            (["extract","a","--risk","small","--available",""], "manual"),
            (["debug", "a"], "manual"), (["debug", "a", "--risk", "risky"], "manual"),
            (["design", "a", "--risk", "small", "--retry"], "manual"),
            (["extract", "a", "--risk", "small", "--warm", "--instance", "codex_private"], "inline"),
            (["implement", "a", "--risk", "small", "--vendor", "claude",
              "--available", "codex_private"], "queue")]:
            self.assertEqual(self.cli(*args)["action"], action)
        self.pool.chmod(0o644)
        self.assertEqual(self.cli("extract", "a", "--risk", "small")["reason"], "pool-unavailable")
        self.pool.chmod(0o600)
        self.source.unlink()
        self.assertEqual(self.cli("extract", "a", "--risk", "small")["reason"], "t3-state-unavailable")
        self.assertFalse(self.source.exists())

    def test_bad_pool_and_bounded_concurrency(self):
        def launch(i):
            return self.cli("debug", str(i), "--risk", "small", "--vendor", "codex")["action"]
        with ThreadPoolExecutor(5) as pool:
            self.assertCountEqual(list(pool.map(launch, range(5))), ["spawn"]*2 + ["queue"]*3)
        for data in (None, {}, {"instances":[{"vendor":"unsupported"}]}):
            self.pool.write_text(json.dumps(data))
            self.assertEqual(launch(10), "manual")

    def test_atomic_claim_release_expiry_and_privacy(self):
        args = ("implement", "private-work", "--risk", "small")
        with ThreadPoolExecutor(5) as pool:
            rows = list(pool.map(lambda _: self.cli(*args), range(5)))
        self.assertCountEqual([row["action"] for row in rows], ["spawn"] + ["join"] * 4)
        lease = next(row["lease"] for row in rows if row["action"] == "spawn")
        self.assertNotIn(b"private", self.state.read_bytes())
        self.assertTrue(self.cli("release", lease)["released"])
        self.assertFalse(self.cli("release", lease)["released"])
        self.assertEqual(self.cli(*args)["tier"], "normal")
        self.sql(self.state, "UPDATE leases SET expires=0")
        self.assertEqual(self.cli(*args)["action"], "spawn")

    def test_live_load_and_review_headroom(self):
        self.sql(self.source, """
            INSERT INTO orchestration_v2_projection_runs VALUES ('codex_private','running');
            INSERT INTO orchestration_v2_projection_subagents VALUES
                ('codex_private','running','provider_native'),('codex_private','running','app_owned');
        """)
        before = self.source.read_bytes()
        result = self.cli("extract", "a", "--risk", "small")
        self.assertEqual((result["alias"], result["target"]["options"]), ("fast", {"effort":"medium"}))
        self.assertEqual(self.cli("implement","b","--risk","small","--vendor","codex")["action"], "queue")
        rev = self.cli("review","c","--risk","small","--fresh","--author","claude",
                       "--slot","primary","--head","f"*40)
        self.assertEqual(rev["target"]["options"], {"reasoningEffort":"medium"})
        self.assertEqual(before, self.source.read_bytes())

    def test_pin_conflict_is_not_temporary_unavailability(self):
        opts = ["implement", "job", "--risk", "small", "--vendor", "codex"]
        for invalid in ("claudeAgent_2", "codex_unknown"):
            self.assertEqual(self.cli(*opts, "--instance", invalid),
                             {"action":"manual", "reason":"pin-conflict"})
        self.assertEqual(self.cli(*opts, "--instance", "codex_private", "--available",
                                  "claudeAgent_2")["action"], "queue")
        self.assertEqual(self.cli(*opts, "--instance", "codex_private")["action"], "spawn")

    def set_advisory(self, value):
        config = json.loads(self.pool.read_text())
        config["pm_advisory_concurrency"] = value
        self.pool.write_text(json.dumps(config))

    def test_pm_concurrency_requires_explicit_boolean(self):
        self.sql(self.source, """INSERT INTO orchestration_v2_projection_runs VALUES
            ('codex_private','running'), ('codex_private','queued')""")
        args = ("pm", "job", "--risk", "small", "--vendor", "codex")
        self.assertEqual(self.cli(*args)["action"], "queue")
        self.set_advisory(False)
        self.assertEqual(self.cli(*args)["action"], "queue")
        for value in (1, 0, "true", None, [], {}):
            self.set_advisory(value)
            self.assertEqual(self.cli(*args)["reason"], "invalid-pool")
        self.set_advisory(True)
        self.assertEqual(self.cli(*args)["action"], "spawn")
        self.assertEqual(self.cli("pm", "next", "--risk", "small", "--vendor", "codex")["action"], "spawn")

    def test_pm_shared_cap_prefers_normal_capacity_and_keeps_pins(self):
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                 ",".join(["('claudeAgent','queued')"] * 5 + ["('codex_private','running')"]))
        args = ("--risk", "small", "--instance", "claudeAgent_2")
        self.assertEqual(self.cli("pm", "pinned", *args)["action"], "queue")
        self.set_advisory(True)
        self.assertEqual(self.cli("pm", "free", "--risk", "small")["vendor"], "codex")
        self.assertEqual(self.cli("pm", "pinned", *args)["vendor"], "claude")
        self.assertEqual(self.cli("pm", "conflict", *args, "--vendor", "codex")["reason"], "pin-conflict")
        self.assertEqual(self.cli("pm", "absent", *args, "--available", "codex_private")["action"], "queue")
        self.assertEqual(self.cli("pm", "risk", "--risk", "risky")["reason"], "risk-policy")
        self.assertEqual(self.cli("director", "other", *args)["action"], "queue")

    def test_pm_tie_depends_on_work_key_and_instance_not_pool_order(self):
        def choose(key):
            row = self.cli("pm", key, "--risk", "small")
            self.assertTrue(self.cli("release", row["lease"])["released"])
            return row["target"]["providerInstanceId"]

        # Fixed vectors for the two synthetic instance IDs above.
        for _ in range(2):
            self.assertEqual(choose("alpha"), "codex_private")
            self.assertEqual(choose("gamma"), "claudeAgent_2")
            config = json.loads(self.pool.read_text())
            config["instances"].reverse()
            self.pool.write_text(json.dumps(config))

        # Even the key that preferred Codex must choose the less loaded seat.
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs "
                              "VALUES ('codex_private','running')")
        self.assertEqual(choose("alpha"), "claudeAgent_2")

    def test_pm_overflow_balances_leases_and_keeps_other_caps(self):
        self.set_advisory(True)
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                 ",".join(["('claudeAgent_2','running')", "('codex_private','queued')"] * 3))
        with ThreadPoolExecutor(5) as pool:
            rows = list(pool.map(lambda _: self.cli("pm", "same", "--risk", "small"), range(5)))
        self.assertCountEqual([row["action"] for row in rows], ["spawn"] + ["join"] * 4)
        first = next(row for row in rows if row["action"] == "spawn")
        second = self.cli("pm", "next", "--risk", "small")
        self.assertCountEqual([first["vendor"], second["vendor"]], ["claude", "codex"])
        self.assertTrue(self.cli("release", first["lease"])["released"])
        for role in ("director", "implement", "design", "debug", "extract"):
            self.assertEqual(self.cli(role, role, "--risk", "small")["action"], "queue")
        self.assertEqual(self.cli("review", "pr", "--risk", "small", "--author", "claude",
                                  "--fresh", "--slot", "primary", "--head", "a"*40)["action"], "queue")

    def test_exhausted_seat_returns_at_its_announced_reset(self):
        self.resources()
        args = ["pm", "job", "--risk", "small", "--instance", "codex_private"]
        def record(**signal):
            proc = subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                                  input=json.dumps({"instance": "codex_private", "state": "exhausted", **signal}),
                                  env=self.env, text=True, capture_output=True, check=True)
            return json.loads(proc.stdout)
        self.assertIn("until", record()["hint"])
        self.assertIn("until", record(until=3600)["hint"])
        row = self.sampled(*args)
        self.assertEqual((row["reason"], "retry_after_s" in row), ("provider-blocked", False))
        self.assertNotIn("hint", record(until=4102444800))
        self.assertGreater(self.sampled(*args)["retry_after_s"], 0)
        self.assertNotIn("hint", record(until=3600))  # Seconds to wait, not a time: the known reset stays.
        self.assertGreater(self.sampled(*args)["retry_after_s"], 0)
        record()  # A second report without the time keeps the known reset.
        self.assertGreater(self.sampled(*args)["retry_after_s"], 0)
        for enabled in (True, False):
            self.resources(enabled)
            self.sql(self.state, "UPDATE limits SET state='exhausted',until_ts=10")
            self.assertEqual(self.sampled(*args)["action"], "spawn", enabled)
            self.sql(self.state, "DELETE FROM leases")
        self.resources()
        # A throttle after the elapsed reset is a new wait, not part of the old limit.
        self.sql(self.state, "UPDATE limits SET state='exhausted',until_ts=10")
        record(state="throttled", until=4102444800)
        self.assertGreater(self.sampled(*args)["retry_after_s"], 0)

    def test_throttle_and_exhaustion_are_kept_apart(self):
        far, reset = 4102444800, 4102444000
        pm = ["pm", "job", "--risk", "small", "--instance", "codex_private"]
        def record(state, until=None):
            subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                           input=json.dumps(dict(instance="codex_private", state=state, until=until)),
                           env=self.env, text=True, capture_output=True, check=True)
        def rows(table):
            with sqlite3.connect(self.state) as db:
                return db.execute(f"SELECT * FROM {table}").fetchall()
        orders = {"throttle last": [("exhausted", reset), ("throttled", far)],
                  "throttle first": [("throttled", far), ("exhausted", reset)],
                  "reset repeated": [("throttled", far), ("exhausted", reset), ("exhausted", None)]}
        for enabled in (True, False):
            for name, signals in orders.items():
                with self.subTest(name, resources=enabled):
                    self.resources(enabled)
                    record("available")
                    for signal in signals:
                        record(*signal)
                    # The row holds only the quota reset.
                    self.assertEqual(rows("limits")[0][2:], ("exhausted", reset))
                    if enabled:
                        self.assertGreater(self.sampled(*pm)["retry_after_s"], reset - time.time() + 700)
                    self.sql(self.state, "UPDATE limits SET until_ts=10")
                    # Quota is back but the throttle holds: no launch.
                    self.assertEqual(self.sampled(*pm)["action"], "queue")
                    self.assertEqual((rows("limits")[0][2:], rows("throttles")), (("throttled", far), []))
                    self.assertEqual(self.sampled(*pm)["action"], "queue")
            # A throttle that ends before the reset adds nothing, and `available` clears both.
            for finish in ("reset", "available"):
                record("exhausted", reset)
                record("throttled", int(time.time()) + 60)
                if finish == "available":
                    record("available")
                    self.assertEqual(rows("throttles"), [])
                else:
                    self.sql(self.state, "UPDATE limits SET until_ts=10; UPDATE throttles SET until_ts=5")
                self.assertEqual(self.sampled(*pm)["action"], "spawn", finish)
                self.sql(self.state, "DELETE FROM leases")

    def test_elapsed_throttle_after_the_reset_needs_recovery(self):
        # The answer must not depend on a call that landed between both times.
        pm = ["pm", "job", "--risk", "small", "--instance", "codex_private"]
        key = hashlib.sha256(b"codex_private").hexdigest()[:32]
        for enabled in (True, False):
            self.resources(enabled)
            for between in (True, False):
                with self.subTest(resources=enabled, between=between):
                    self.sampled(*pm[:1], "other", *pm[2:])  # Creates the tables.
                    self.sql(self.state, f"""DELETE FROM leases;
                        INSERT OR REPLACE INTO limits VALUES('{key}',5,'exhausted',10);
                        INSERT OR REPLACE INTO throttles VALUES('{key}',5,{4102444800 if between else 20})""")
                    if between:
                        self.assertEqual(self.sampled(*pm)["action"], "queue")
                        self.sql(self.state, "UPDATE limits SET until_ts=20")
                    self.assertEqual(self.sampled(*pm)["action"], "queue")
                    self.sql(self.state, "UPDATE limits SET state='available'")

    def test_advisory_pm_still_requires_capacity_recovery_and_live_tier(self):
        self.set_advisory(True)
        args = [sys.executable, "-IB", TOOL, "pm", "job", "--risk", "small", "--catalog"]
        def choose(tier):
            catalog = {"claudeAgent_2": {tier: "choice"}}
            return json.loads(subprocess.check_output(args, input=json.dumps(catalog).encode(), env=self.env))
        for state in ("exhausted", "throttled", "available"):
            subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                           input=json.dumps(dict(instance="claudeAgent_2", state=state, until=None if state == "exhausted" else 1)),
                           env=self.env, text=True, capture_output=True, check=True)
            self.assertEqual(choose("normal")["action"], "queue")
            self.assertEqual(choose("top")["action"], "spawn" if state == "available" else "queue")

    def test_explicit_capacity_and_shared_cap(self):
        opts = ["--risk", "small", "--instance", "claudeAgent_2"]
        for state in ("exhausted", "throttled", "available"):
            subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                           input=json.dumps(dict(instance="claudeAgent_2", state=state, until=None if state == "exhausted" else 1)),
                           env=self.env, text=True, capture_output=True, check=True)
            result = self.cli("design", "a", *opts)
            self.assertEqual(result["action"], "spawn" if state == "available" else "queue")
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                 ",".join(["('claudeAgent','queued')"] * 5))
        self.assertEqual(self.cli("debug","b", *opts)["action"], "queue")

    def test_independent_reviews(self):
        args = ["review", "pr", "--author", "codex", "--risk", "risky"]
        self.assertEqual(self.cli(*args)["action"], "manual")
        args += ["--fresh", "--head", "a"*40, "--slot"]
        conflict = {"action":"manual", "reason":"pin-conflict"}
        self.assertEqual(self.cli(*args, "primary", "--vendor", "codex"), conflict)
        self.assertEqual(self.cli(*args, "primary", "--instance", "codex_private"), conflict)
        self.assertEqual(self.cli(*args, "adversarial", "--instance", "claudeAgent_2"), conflict)
        first = self.cli(*args, "primary")
        self.assertEqual(first["target"]["providerInstanceId"], "claudeAgent_2")
        self.assertEqual(self.cli(*args, "primary")["action"], "join")
        self.assertEqual(self.cli(*args, "adversarial")["target"]["providerInstanceId"], "codex_private")
        self.assertEqual(self.cli(*args[:-2], "b"*40, "--slot", "primary")["action"], "spawn")

    def resources(self, enabled=True):
        config = json.loads(self.pool.read_text())
        config["resource_admission"] = enabled
        self.pool.write_text(json.dumps(config))

    def sampled(self, *args, cpu=15, catalog=None, pilot_choices=None):
        # Exercise the actual CLI and SQLite transaction in independent processes.
        script = """
import runpy, sys
from pathlib import Path
import json, types
choices = json.loads(sys.argv.pop(1))
if choices is not None:
    def select(directory, key):
        assert directory == Path.home() / ".claude/dispatch/pilot"
        assert key == "test-key"
        if not choices:
            raise ValueError
        return choices.pop(0)
    sys.modules["pilot"] = types.SimpleNamespace(select=select)
cpu = int(sys.argv.pop(1))
sys.argv.pop(0)
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import resource_gate
resource_gate._sample = lambda: (cpu, 40.0, 'normal')
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        cmd = [sys.executable, "-IB", "-c", script, json.dumps(pilot_choices), str(cpu), TOOL, *args]
        payload = json.dumps(catalog).encode() if catalog is not None else None
        return json.loads(subprocess.check_output(cmd, env=self.env, input=payload))

    def test_pilot_gates_and_evidence(self):
        choice = dict(tier="small", effort="low", study="a" * 64)
        full = {"codex_private": dict(normal="N", small="S")}
        def choose(*flags, plan=(choice, choice), catalog=full, role="implement", risk="small"):
            return self.sampled(role, "test-key", "--risk", risk, "--pilot", *flags, "--catalog",
                                catalog=catalog, pilot_choices=plan)

        for flags in (["--warm"], ["--vendor", "codex"], ["--instance", "codex_private"],
                      ["--effort-pin", "medium"], ["--available", "codex_private"],
                      ["--escalate", "architecture"], ["--pilot"], ["--fresh"]):
            self.assertEqual(choose(*flags)["action"], "manual")
        self.assertEqual(choose(role="design")["action"], "manual")
        self.assertEqual(choose(risk="risky")["action"], "manual")
        self.assertEqual(self.cli("implement", "test-key", "--risk", "small", "--pilot")["action"], "manual")
        for plan in ([], [choice], [dict(choice, tier="top")], [dict(choice, effort="high")],
                     [dict(choice, study="private")], [choice, dict(choice, study="c" * 64)]):
            self.assertEqual(choose(plan=plan)["action"], "manual")
        for partial in (dict(normal="N"), dict(small="S")):
            self.assertEqual(choose(catalog={"codex_private": partial})["action"], "queue")
        route = choose()
        self.assertEqual(route["alias"], "fast")
        self.assertTrue(route["constraints"]["fresh_context"])
        self.assertEqual(route["launch"]["target"], dict(providerInstanceId="codex_private",
                                                        options=dict(reasoningEffort="low"), model="S"))
        self.assertEqual(choose()["action"], "join")
        normal = dict(choice, tier="normal", effort="medium")
        self.assertEqual(choose(plan=[normal, normal])["reason"], "pilot-changed")
        ordinary = ["implement", "test-key", "--risk", "small", "--catalog"]
        self.assertEqual(self.sampled(*ordinary, catalog=full)["reason"], "existing-lease")
        self.cli("release", route["lease"])
        db = sqlite3.connect(self.state.with_name("decisions.sqlite3"))
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT tier,effort,routing_reason,study FROM launch_choices").fetchall(),
                         [("small", "low", "pilot", choice["study"])])
        self.assertEqual(choose(catalog={"claudeAgent_2": full["codex_private"]})["action"], "queue")
        self.assertEqual(choose(catalog={"codex_private": dict(normal="N", small="S2")})["reason"],
                         "pilot-model-changed")
        retry = choose()
        self.assertEqual(retry["target"], route["target"])
        self.cli("release", retry["lease"])
        self.assertEqual(self.sampled(*ordinary, catalog=full)["action"], "spawn")
        self.assertEqual(choose()["reason"], "existing-lease")

    def test_pilot_baseline_cooldown(self):
        self.resources()
        self.sampled("model-throttle", "codex_private", "--catalog", catalog={"codex_private": dict(normal="N")})
        choice = dict(tier="small", effort="low", study="b" * 64)
        row = self.sampled("implement", "test-key", "--risk", "small", "--pilot", "--catalog",
                           catalog={"codex_private": dict(normal="N", small="S")}, pilot_choices=[choice, choice])
        self.assertEqual(row["reason"], "model-throttled")

    def test_resources_snapshot_is_read_only(self):
        before = list(self.pool.parent.iterdir())
        self.assertNotEqual(self.sampled("resources").get("action"), "manual")
        self.assertEqual(list(self.pool.parent.iterdir()), before)
        self.resources()
        self.sampled("implement", "job", "--risk", "small")
        files = {path: path.read_bytes() for path in self.pool.parent.iterdir()}
        self.assertNotEqual(self.sampled("resources").get("action"), "manual")
        self.assertEqual(files, {path: path.read_bytes() for path in self.pool.parent.iterdir()})

    def test_resources_advisory_for_all_roles(self):
        self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                 ",".join(["('claudeAgent_2','running')"] * 7))
        opts = ["--risk", "small", "--instance", "claudeAgent_2"]
        self.resources(1)
        self.assertEqual(self.cli("pm", "job", *opts)["reason"], "invalid-pool")
        self.resources(False)
        self.assertEqual(self.cli("pm", "job", *opts), {"action": "queue"})
        self.resources()
        for role in ("pm", "director", "implement", "extract", "debug", "design", "review"):
            review = ["--fresh", "--slot", "primary", "--head", "a"*40, "--author", "codex"]
            result = self.sampled(role, role, *opts, *(review if role == "review" else []))
            self.assertEqual(result["action"], "spawn", result)
            self.assertEqual(result["target"]["providerInstanceId"], "claudeAgent_2")
        self.assertEqual(self.sampled("pm", "pm", *opts, cpu=99)["action"], "join")
        self.assertEqual(self.sampled("pm", "fresh", *opts, "--warm", cpu=99)["action"], "inline")
        self.assertEqual(self.sampled("pm", "none", *opts, "--available", "absent")["reason"],
                         "no-eligible-instance")

    def test_resource_ranking(self):
        self.resources()
        config = json.loads(self.pool.read_text())
        config["instances"].append(dict(id="claudeAgent_more", vendor="claude", slots=3))
        self.pool.write_text(json.dumps(config))

        def choose(role, key="gamma", *flags):
            row = self.sampled(role, key, "--risk", "small", *flags)
            self.assertTrue(self.cli("release", row["lease"])["released"])
            return row["target"]["providerInstanceId"]

        for role in ("design", "debug", "director", "extract"):
            flags = ("--available", "codex_private", "--available", "claudeAgent_2")
            self.assertEqual(choose(role, "alpha", *flags), "codex_private")
            self.assertEqual(choose(role, "gamma", *flags), "claudeAgent_2")

        def add(name, count, status):
            self.sql(self.source, "INSERT INTO orchestration_v2_projection_runs VALUES " +
                     ",".join([f"('{name}','{status}')"] * count))

        add("claudeAgent_more", 5, "queued")
        add("codex_private", 1, "running")
        self.assertEqual(choose("implement"), "codex_private")
        self.assertEqual(choose("implement", "pin", "--vendor", "claude"), "claudeAgent_2")
        add("codex_private", 1, "running")
        self.assertEqual(choose("implement"), "claudeAgent_2")
        self.sql(self.source, "DELETE FROM orchestration_v2_projection_runs "
                              "WHERE provider_instance_id='codex_private'")
        add("codex_private", 1, "running")
        subprocess.run([sys.executable, TOOL.with_name("agent-dispatch"), "capacity"],
                       input=json.dumps(dict(instance="claudeAgent_more", state="exhausted")),
                       env=self.env, text=True, capture_output=True, check=True)
        self.assertEqual(choose("implement"), "claudeAgent_2")
        self.assertEqual(choose("pm"), "claudeAgent_2")

    def test_resources_concurrent_reservations(self):
        self.resources()
        def choose(index):
            return self.sampled("implement", str(index), "--risk", "small", cpu=84)
        with ThreadPoolExecutor(6) as pool:
            rows = list(pool.map(choose, range(6)))
        self.assertCountEqual([row.get("reason", row["action"]) for row in rows],
                              ["spawn"] + ["resource-projected"] * 5)
        first = next(row for row in rows if row["action"] == "spawn")
        self.assertTrue(self.cli("release", first["lease"])["released"])
        self.assertGreater(choose(7)["retry_after_s"], 0)

    def test_passive_recovery_only_from_unambiguous_later_success(self):
        self.resources()
        args = ["pm", "job", "--risk", "small", "--instance", "codex_private"]
        self.cli("status", "init")
        key = hashlib.sha256(b"codex_private").hexdigest()[:32]
        self.sql(self.state, f"INSERT INTO limits VALUES('{key}',1,'throttled',10)")
        def blocked():
            self.assertEqual(self.sampled(*args)["reason"], "provider-blocked")
        blocked()  # Legacy schema lacks timestamps.
        self.sql(self.source, """
            ALTER TABLE orchestration_v2_projection_runs ADD COLUMN requested_at;
            ALTER TABLE orchestration_v2_projection_runs ADD COLUMN completed_at;
            INSERT INTO orchestration_v2_projection_runs VALUES
            ('codex_private','cancelled',NULL,NULL),
            ('codex_private','rolled_back','1970-01-01T00:00:16Z',NULL),
            ('codex_private','cancelled','1970-01-01T00:00:20Z','1970-01-01T00:00:21Z'),
            ('claudeAgent_2','completed','1970-01-01T00:00:20Z','1970-01-01T00:00:21Z'),
            ('codex_private','completed','1970-01-01T00:00:09Z','1970-01-01T00:00:22Z');
        """)
        blocked()
        self.sql(self.source, """
            INSERT INTO orchestration_v2_projection_runs VALUES
            ('codex_private','completed','1970-01-01T00:00:12Z','1970-01-01T00:00:14Z'),
            ('codex_private','failed','1970-01-01T00:00:15Z','1970-01-01T00:00:17Z');
        """)
        blocked()
        self.sql(self.source, "UPDATE orchestration_v2_projection_runs SET completed_at=NULL WHERE status='failed'")
        blocked()
        self.sql(self.source, "UPDATE orchestration_v2_projection_runs SET status='unknown', "
                              "completed_at='1970-01-01T00:00:17Z' WHERE status='failed'")
        blocked()
        self.sql(self.source, "DELETE FROM orchestration_v2_projection_runs WHERE status='unknown'")
        self.sql(self.state, "UPDATE limits SET state='exhausted',until_ts=NULL")
        blocked()
        self.sql(self.state, "UPDATE limits SET state='throttled',until_ts=4102444800")
        self.assertGreater(self.sampled(*args)["retry_after_s"], 0)
        self.sql(self.state, "UPDATE limits SET until_ts=10")
        self.resources(False)
        self.assertEqual(self.cli(*args), {"action": "queue"})
        self.resources()
        self.assertEqual(self.sampled(*args)["action"], "spawn")
        self.assertEqual(self.cli("pm", "other", *args[2:], "--warm")["action"], "inline")
        # A delayed explicit signal received before this allocation must win.
        db = sqlite3.connect(self.state)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT state,ts FROM limits").fetchone(), ("available", 1))
        with db:
            db.execute("UPDATE limits SET state='exhausted', ts=30 WHERE ts<=30")
        self.assertEqual(self.sampled("pm", "other", *args[2:])["reason"], "provider-blocked")

    def test_primary_review_without_a_second_vendor(self):
        self.resources()
        flags = ["--risk", "risky", "--author", "claude", "--fresh", "--head", "a"*40]
        first = ["review", "job", *flags, "--slot", "primary", "--no-second-vendor"]
        self.assertEqual(self.sampled(*first)["reason"], "second-vendor-not-blocked")
        key = hashlib.sha256(b"codex_private").hexdigest()[:32]
        for state, until in (("throttled", 4102444800), ("available", "NULL"), ("exhausted", 10)):
            self.sql(self.state, f"INSERT OR REPLACE INTO limits VALUES('{key}',1,'{state}',{until})")
            self.assertEqual(self.sampled(*first)["reason"], "second-vendor-not-blocked", state)
        self.sql(self.state, f"INSERT OR REPLACE INTO limits VALUES('{key}',1,'exhausted',NULL)")
        self.assertEqual(self.sampled(*first[:-1])["reason"], "provider-blocked")
        self.assertEqual(self.sampled(*first)["vendor"], "claude")
        self.assertEqual(self.sampled("review", "job", *flags, "--slot", "adversarial")["vendor"], "claude")
        self.assertEqual(self.sampled("review", "x", *flags, "--slot", "adversarial", "--no-second-vendor")["reason"],
                         "no-second-vendor-is-for-primary")
        self.assertEqual(self.sampled("pm", "x", "--risk", "small", "--no-second-vendor")["reason"], "review-only-flags")
        # A pool without the required vendor shows no limit, so it is no exception.
        self.sql(self.state, "DELETE FROM limits")
        config = json.loads(self.pool.read_text())
        config["instances"] = [seat for seat in config["instances"] if seat["vendor"] == "claude"]
        self.pool.write_text(json.dumps(config))
        self.assertEqual(self.sampled(*first)["reason"], "second-vendor-not-blocked")

    def test_scoped_model_throttle(self):
        instance = "codex_private"
        model = "private-model"
        def catalog(*args, tiers=None):
            data = {instance: {"top": model} if tiers is None else tiers}
            cmd = [sys.executable, "-IB", TOOL, *args, "--catalog"]
            return json.loads(subprocess.check_output(cmd, env=self.env, input=json.dumps(data).encode()))
        self.resources()
        record = ["model-throttle", instance]
        self.assertEqual(catalog(*record, tiers={"top": model, "small": model})["action"], "manual")
        self.assertEqual(catalog(*record), {"action": "recorded", "retry_after_s": 60})
        args = ["pm", "job", "--risk", "small", "--instance", instance, "--warm"]
        self.assertEqual(catalog(*args)["reason"], "model-throttled")
        self.assertGreater(self.cli(*args)["retry_after_s"], 0)
        self.assertEqual(catalog(*args, tiers={"top": "alternative"})["action"], "inline")
        self.assertEqual(self.cli(*args[:-2], "claudeAgent_2", "--warm")["action"], "inline")
        for path in (self.state, self.pool.with_name("decisions.sqlite3")):
            for value in (instance, model):
                self.assertNotIn(value.encode(), path.read_bytes())
        self.sql(self.state, "UPDATE model_limits SET expires=1")
        self.assertEqual(catalog(*args)["action"], "inline")

    def test_capacity_waits_for_allocator_and_preserves_signal_time(self):
        self.resources()
        self.cli("status", "init")
        # Acknowledge the first open attempt to avoid timing against process
        # startup. Advance the clock during the wait to catch re-dated signals.
        script = """
import runpy, sys, time
from pathlib import Path
sys.argv.pop(0)
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import dispatch
original = dispatch.open_db
time.time = lambda: 100
def opening():
    if time.time() == 100:
        print("opening", flush=True)
    time.time = lambda: 300
    return original()
dispatch.open_db = opening
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        cmd = [sys.executable, "-IB", "-c", script, TOOL.with_name("agent-dispatch"), "capacity"]
        db = sqlite3.connect(self.state)
        self.addCleanup(db.close)
        for lock, state in (("IMMEDIATE", "exhausted"), ("EXCLUSIVE", "available")):
            db.execute("BEGIN " + lock)
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, env=self.env) as proc:
                proc.stdin.write(json.dumps(dict(instance="codex_private", state=state)))
                proc.stdin.close()
                self.assertEqual(proc.stdout.readline().strip(), "opening")
                time.sleep(0.45)
                if state == "available":
                    db.execute("UPDATE limits SET ts=200")
                db.commit()
                self.assertEqual(proc.wait(timeout=10), 0)
                self.assertEqual(json.load(proc.stdout)["updated"], state == "exhausted")
            result = self.sampled("implement", "job", "--risk", "small", "--instance", "codex_private")
            self.assertEqual(result["reason"], "provider-blocked")

    def test_throttle_after_exhaustion_cannot_enable_passive_recovery(self):
        self.resources()
        self.sql(self.source, """
            ALTER TABLE orchestration_v2_projection_runs ADD COLUMN requested_at;
            ALTER TABLE orchestration_v2_projection_runs ADD COLUMN completed_at;
            INSERT INTO orchestration_v2_projection_runs VALUES
            ('codex_private','completed','1970-01-01T00:02:00Z','1970-01-01T00:02:10Z');
        """)
        script = """
import runpy, sys, time
sys.argv.pop(0)
received = int(sys.argv.pop())
time.time = lambda: received
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        cmd = [sys.executable, "-IB", "-c", script, TOOL.with_name("agent-dispatch"), "capacity"]
        args = ["pm", "job", "--risk", "small", "--instance", "codex_private"]

        def signal(state, ts):
            data = json.dumps(dict(instance="codex_private", state=state)).encode()
            output = subprocess.check_output([*cmd, str(ts)], env=self.env, input=data)
            self.assertTrue(json.loads(output)["updated"])

        signal("throttled", 20)
        recovered = self.sampled(*args)
        self.assertEqual(recovered["action"], "spawn")
        self.cli("release", recovered["lease"])
        signal("exhausted", 10)
        self.assertEqual(self.sampled(*args)["reason"], "provider-blocked")
        signal("available", 20)
        signal("throttled", 40)
        signal("exhausted", 30)
        self.assertEqual(self.sampled(*args)["reason"], "provider-blocked")
        for state in ("exhausted", "throttled", "available"):
            signal(state, 50)
            result = self.sampled(*args)
            self.assertEqual(result["action"], "spawn" if state == "available" else "queue")
