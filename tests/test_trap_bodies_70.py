"""Issue #70: trap handler strings must be parsed like eval / sh -c bodies."""

import datetime
import importlib.util
import os
import subprocess
import time

from test_guards import HOOKS, R2Base
import unittest

PAST = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


def load_shellparse():
    spec = importlib.util.spec_from_file_location("shellparse70", os.path.join(HOOKS, "lib/shellparse.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TrapShellparse(unittest.TestCase):
    def setUp(self):
        self.sp = load_shellparse()

    def names(self, cmd):
        return [c.name for c in self.sp.all_commands(cmd)]

    def test_reset_and_list_forms_are_only_the_trap_command(self):
        for cmd in ("trap - EXIT", "trap -p", "trap -P", "trap -l", "trap 0 EXIT", "trap EXIT"):
            self.assertEqual(self.names(cmd), ["trap"], cmd)

    def test_handler_checked_at_registration_and_at_end(self):
        self.assertEqual(self.names("trap 'echo a' EXIT; echo b"), ["trap", "echo", "echo", "echo"])

    def test_unparsable_origin_tags(self):
        _c, bad = self.sp.all_commands_partial("trap 'x $(' EXIT")
        self.assertEqual([b.origin for b in bad], ["trap"])
        _c, bad = self.sp.all_commands_partial("echo \"echo 'a\" | sh")
        self.assertEqual([b.origin for b in bad], ["piped"])

    def test_timing_2000_traps(self):
        cmd = "; ".join("trap 'echo %d' EXIT" % i for i in range(2000))
        t = time.time()
        self.sp.all_commands_partial(cmd)
        self.assertLess(time.time() - t, 1.0)

    def test_timing_3000_command_body(self):
        cmd = "trap '%s' EXIT" % "; ".join("echo %d" % i for i in range(3000))
        t = time.time()
        self.sp.all_commands_partial(cmd)
        self.assertLess(time.time() - t, 1.0)


class TrapProdGuard(R2Base):
    hook = "prod-guard.py"

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.dir, ".claude"), exist_ok=True)
        with open(os.path.join(self.dir, ".env"), "w") as f:
            f.write("SECRET=x\n")

    def test_trap_prod_write_denied(self):
        cmd = "trap 'kubectl --context gke_x_prodcluster delete pod p' EXIT"
        self.assertDeny(self.sh(cmd), cmd)

    def test_trap_secret_read_denied(self):
        cmd = "trap 'cat .env' EXIT"
        self.assertDeny(self.sh(cmd), cmd)

    def test_trap_nested_secret_denied(self):
        cmd = 'trap "trap \'cat .env\' EXIT" INT'
        self.assertDeny(self.sh(cmd), cmd)

    def test_trap_cleanup_allowed(self):
        self.assertIsNone(self.sh("trap 'rm -f \"$tmp\"' EXIT"))

    def test_trap_kill_jobs_allowed(self):
        self.assertIsNone(self.sh("trap 'kill $(jobs -p)' EXIT"))

    def test_trap_popd_return_allowed(self):
        self.assertIsNone(self.sh("trap 'popd >/dev/null' RETURN"))

    def test_trap_remove_allowed(self):
        self.assertIsNone(self.sh("trap - EXIT"))

    def test_trap_print_allowed(self):
        self.assertIsNone(self.sh("trap -p"))

    def test_dynamic_trap_ansi_c_denied(self):
        self.assertDeny(self.sh("trap $'cat .env' EXIT"), "ansi-c")

    def test_dynamic_trap_command_subst_denied(self):
        self.assertDeny(self.sh('trap "$(echo \'cat .env\')" EXIT'), "cmd sub")

    def test_dynamic_trap_embedded_subst_denied(self):
        self.assertDeny(self.sh('trap "cat $(echo .env)" EXIT'), "embedded sub")

    def test_dynamic_trap_unknown_var_denied(self):
        self.assertDeny(self.sh('trap "$X" EXIT'), "unknown var")

    def test_dynamic_trap_known_var_still_denied(self):
        self.assertDeny(self.sh("x='cat .env'; trap \"$x\" EXIT"), "known var")

    def test_trap_body_cd_does_not_shift_cwd(self):
        cmd = "cd .claude; trap 'cd /tmp' EXIT; echo '{}' > settings.json"
        self.assertDeny(self.sh(cmd, cwd=self.home), cmd)

    def test_trap_body_cd_does_not_shift_cwd_and_form(self):
        cmd = "cd .claude && trap 'cd /tmp' EXIT && echo '{}' > settings.json"
        self.assertDeny(self.sh(cmd, cwd=self.home), cmd)

    # --- round 2
    def deny_home(self, cmd):
        self.assertDeny(self.sh(cmd, cwd=self.home), cmd)

    def test_r2_1_trap_p_and_reset_keep_their_redirect(self):
        self.deny_home("trap -p > .claude/settings.json")
        self.deny_home("trap - EXIT > .claude/settings.json")

    def test_r2_2_registration_redirect_stays_on_trap(self):
        self.deny_home("trap 'echo ok' EXIT > .claude/settings.json; cd /tmp")
        cmd = "trap 'cat .env' EXIT >/dev/null"
        self.assertDeny(self.sh(cmd), cmd)

    def test_r2_3_nested_scripts_keep_the_tail(self):
        self.deny_home("cd .claude; sh -c \"trap 'cd /tmp' EXIT; echo '{}' > settings.json\"")
        self.deny_home("cd .claude; eval \"trap 'cd /tmp' EXIT; echo '{}' > settings.json\"")

    def test_r2_4_timing(self):
        self.deny_home("cd .claude; trap 'echo hi > settings.json' ERR; false; cd /tmp")
        self.deny_home("cd .claude; (trap 'echo hi > settings.json' EXIT); cd /tmp")
        self.deny_home("cd .claude; trap 'echo hi > settings.json' EXIT | cat; cd /tmp")
        cmd = "trap 'kubectl config use-context gke_x_prodcluster' DEBUG; kubectl delete pod p"
        self.assertDeny(self.sh(cmd), cmd)

    def test_r2_4_exit_handler_runs_at_end_of_line(self):
        self.deny_home("trap 'echo hi > settings.json' EXIT; cd .claude")
        self.deny_home("sh -c \"trap 'echo hi > settings.json' EXIT; cd .claude\"")

    def test_r2_5_piped_unparsable_keeps_main_message(self):
        out = self.sh("echo \"echo 'a\" | sh")
        self.assertDeny(out, "piped")
        self.assertIn("cannot parse the quoting", out["permissionDecisionReason"])

    def test_r2_5_unparsable_trap_denied_even_unenforced(self):
        self.write_config({"prod_guard": {"enforce_from": "2999-01-01"}})
        out = self.sh("trap 'echo \"' EXIT")
        self.assertDeny(out, "trap")
        self.assertIn("trap body", out["permissionDecisionReason"])

    def test_r2_6_wrapped_dynamic_handlers_denied(self):
        for cmd in ("builtin trap $'cat .env' EXIT", "command trap \"$(echo 'cat .env')\" EXIT"):
            self.assertDeny(self.sh(cmd), cmd)

    def test_trap_tail_stays_allowed(self):
        for cmd in ("trap '' INT", "trap cleanup EXIT", "trap -l"):
            self.assertIsNone(self.sh(cmd), cmd)


class TrapGuardGit(R2Base):
    hook = "guard-git.py"

    def _verdict(self, cmd):
        out = self.sh(cmd, hook="guard-git.py")
        if out is None:
            return None
        return out["permissionDecision"]

    def test_trap_force_push_same_as_plain(self):
        plain = "git push --force origin main"
        trapped = "trap '%s' EXIT" % plain
        v_plain = self._verdict(plain)
        v_trap = self._verdict(trapped)
        self.assertIsNotNone(v_plain, plain)
        self.assertEqual(v_trap, v_plain, (plain, trapped))

    def test_malformed_trap_plus_push_not_allowed(self):
        cmd = "trap 'x $(' EXIT; git push origin main"
        self.assertDeny(self.sh(cmd, hook="guard-git.py"), cmd)

    def test_malformed_trap_plus_force_push_not_allowed(self):
        cmd = 'trap \'echo "\' EXIT; git push --force origin main'
        self.assertDeny(self.sh(cmd, hook="guard-git.py"), cmd)

    def test_malformed_trap_plus_merge_not_allowed(self):
        cmd = "trap 'echo $(' EXIT; gh pr merge 1 -R org/client --squash"
        out = self.sh(cmd, hook="guard-git.py")
        self.assertDeny(out, cmd)
        self.assertIn("trap body", out["permissionDecisionReason"].lower())

    # --- round 2
    def setUp(self):
        super().setUp()
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null")
        self.client = os.path.join(self.dir, "clientrepo")
        self.tools = os.path.join(self.dir, "tools")
        for d, url in ((self.client, "https://github.com/o/clientrepo.git"),
                       (self.tools, "https://github.com/o/tools.git")):
            os.makedirs(d)
            for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin", url]):
                subprocess.run(["git", "-C", d] + args, check=True, env=env, capture_output=True)

    def at_client(self, cmd):
        return self.sh(cmd, cwd=self.client, hook="guard-git.py")

    def test_r2_3_trap_cd_never_moves_the_line(self):
        plain = self.at_client("gh pr merge 5")
        self.assertEqual(plain["permissionDecision"], "ask")
        for cmd in (
            "bash -c \"trap 'cd ../tools' EXIT; gh pr merge 5\"",
            "eval \"trap 'cd ../tools' EXIT; gh pr merge 5\"",
            "env -S \"bash -c \\\"trap 'cd ../tools' EXIT; gh pr merge 5\\\"\"",
            "bash <<'X'\ntrap 'cd ../tools' EXIT; gh pr merge 5\nX",
            "echo \"trap 'cd ../tools' EXIT; gh pr merge 5\" | sh",
            "trap 'cd ../tools' EXIT; gh pr merge 5",
        ):
            out = self.at_client(cmd)
            self.assertIsNotNone(out, cmd)
            self.assertEqual(out["permissionDecision"], "ask", cmd)

    def test_r2_3_push_through_bash_c(self):
        out = self.at_client("bash -c \"trap 'cd ../tools' EXIT; git push\"")
        self.assertIsNotNone(out)
        self.assertEqual(out["permissionDecision"], "ask")

    def test_r2_5_piped_unparsable_uses_piped_message(self):
        out = self.at_client("echo \"echo 'a\" | sh")
        self.assertDeny(out, "piped")
        self.assertNotIn("trap", out["permissionDecisionReason"].lower())

    def test_r2_5_trap_message_from_origin_not_text(self):
        out = self.at_client("echo \"echo 'a\" | sh # trap")
        self.assertNotIn("trap body", out["permissionDecisionReason"].lower())

    def test_r2_6_wrapped_dynamic_handler_not_allowed(self):
        cmd = "builtin trap $'git push --force origin main' EXIT"
        out = self.at_client(cmd)
        self.assertDeny(out, cmd)


class TrapDirectorGuard(R2Base):
    hook = "director-guard.py"

    def test_unparsable_trap_is_a_finding_not_empty(self):
        dg = importlib.util.spec_from_file_location(
            "dg70", os.path.join(HOOKS, "director-guard.py"))
        mod = importlib.util.module_from_spec(dg)
        dg.loader.exec_module(mod)
        cmd = "trap 'x $(' EXIT; git push origin main"
        found = mod.direct_work("Bash", {"command": cmd})
        self.assertTrue(any(k == "unparsable-trap" for k, _ in found), found)
        self.assertTrue(any(k == "git-write" for k, _ in found), found)

    def test_r2_5_piped_unparsable_is_not_a_trap_finding(self):
        dg = importlib.util.spec_from_file_location("dg70b", os.path.join(HOOKS, "director-guard.py"))
        mod = importlib.util.module_from_spec(dg)
        dg.loader.exec_module(mod)
        found = mod.direct_work("Bash", {"command": "echo \"echo 'a\" | sh"})
        self.assertFalse(any(k == "unparsable-trap" for k, _ in found), found)


if __name__ == "__main__":
    unittest.main()