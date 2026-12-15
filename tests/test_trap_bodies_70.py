"""Issue #70: trap handler strings must be parsed like eval / sh -c bodies."""

import datetime
import os

from test_guards import R2Base
import unittest

PAST = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


class TrapProdGuard(R2Base):
    hook = "prod-guard.py"

    def setUp(self):
        super().setUp()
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

    def test_trap_remove_allowed(self):
        self.assertIsNone(self.sh("trap - EXIT"))

    def test_trap_print_allowed(self):
        self.assertIsNone(self.sh("trap -p"))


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


if __name__ == "__main__":
    unittest.main()