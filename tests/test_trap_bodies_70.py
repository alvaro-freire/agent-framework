"""Issue #70: trap handler strings must be parsed like eval / sh -c bodies."""

import datetime
import importlib.util
import os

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

    def test_trap_remove_no_fake_sig_command(self):
        self.assertEqual(self.sp.all_commands("trap - EXIT"), [])

    def test_trap_option_bare_minus_resets(self):
        self.assertEqual(self.sp.all_commands("trap - EXIT"), [])

    def test_trap_option_print_p(self):
        self.assertEqual(self.sp.all_commands("trap -p"), [])

    def test_trap_option_print_upper_p(self):
        self.assertEqual(self.sp.all_commands("trap -P"), [])

    def test_trap_signal_number_only_resets(self):
        self.assertEqual(self.sp.all_commands("trap 0 EXIT"), [])

    def test_trap_single_operand_resets(self):
        self.assertEqual(self.sp.all_commands("trap EXIT"), [])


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


if __name__ == "__main__":
    unittest.main()