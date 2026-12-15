"""Issue #65: unparsable nested shell text must not make guards decide on fewer commands (#55).

- guard-git / director-guard keep the commands parsed before a bad `echo … | sh`
  (guard-git also denies the unparsable piped text itself).
- Mutation-sensitive tests for #55's fail-closed hunks: `feed_shell_from_echo`
  raising and `exec_leak` treating an unparsable remote command as a leak.
"""

import importlib.util
import os
import unittest

from test_guards import HOOKS, R2Base

BAD_PIPE = "echo 'cat .env\\necho \"' | sh"          # unterminated quote inside the piped text
BAD_EXEC = "kubectl --context gke_x_prodcluster exec p -- sh -c 'cat /var/run/secrets/token; echo \"'"


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HOOKS, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ParsedCommandsKept(unittest.TestCase):
    def test_partial_keeps_commands_and_flags_bad_text(self):
        sp = load("shellparse65", "lib/shellparse.py")
        cmds, bad = sp.all_commands_partial("git add -A; " + BAD_PIPE)
        self.assertIn(["git", "add", "-A"], [c.argv for c in cmds])
        self.assertEqual(len(bad), 1)
        self.assertEqual(sp.all_commands_partial("git add -A")[1], [])

    def test_valid_pipeline_after_bad_one_is_kept(self):  # mutation: `break` after unparsable.append
        sp = load("shellparse65c", "lib/shellparse.py")
        cmds, bad = sp.all_commands_partial(BAD_PIPE + "; echo 'git push --force' | sh")
        self.assertEqual(len(bad), 1)
        self.assertIn(["git", "push", "--force"], [c.argv for c in cmds])

    def test_feed_shell_from_echo_fails_closed(self):  # mutation: #55 `raise` hunk -> `pass`
        sp = load("shellparse65b", "lib/shellparse.py")
        with self.assertRaises(sp.ParseError):
            sp.all_commands(BAD_PIPE)
        with self.assertRaises(sp.ParseError):
            sp.feed_shell_from_echo(sp.walk(BAD_PIPE))


class GuardGitParseError(R2Base):
    hook = "guard-git.py"

    def test_add_all_plus_unparsable_pipe_denies(self):
        out = self.sh("git add -A && " + BAD_PIPE)
        self.assertDeny(out, "cross-hook")
        # the unparsable text alone is denied in guard-git's own words, too
        out = self.sh(BAD_PIPE)
        self.assertDeny(out, BAD_PIPE)
        self.assertIn("cannot parse", out["permissionDecisionReason"])

    def test_bad_pipe_plus_merge_denies(self):
        out = self.sh("gh pr merge 1 -R org/client-app; " + BAD_PIPE)
        self.assertDeny(out, "merge + bad pipe")

    def test_check_segment_called_on_parsed_argv(self):  # mutation: `cmds = []` after the unparsable deny
        gg = load("guardgit65", "guard-git.py")
        seen = []
        real = gg.check_segment
        gg.check_segment = lambda argv, cwd: (seen.append(list(argv)), real(argv, cwd))[1]
        try:
            gg.evaluate("git add -A; gh pr merge 1 -R org/client-app; " + BAD_PIPE, "/tmp")
        finally:
            gg.check_segment = real
        self.assertIn(["git", "add", "-A"], seen)
        self.assertIn(["gh", "pr", "merge", "1", "-R", "org/client-app"], seen)

    def test_clean_pipe_unaffected(self):
        self.assertIsNone(self.sh("echo 'ls' | sh"))


class ProdGuardParseError(R2Base):
    hook = "prod-guard.py"

    def test_unparsable_pipe_denies(self):  # mutation: shellparse `raise` hunk
        self.assertDeny(self.sh(BAD_PIPE), BAD_PIPE)

    def test_exec_leak_unparsable_remote_is_leak(self):  # mutation: exec_leak `return True` hunk
        pg = load("prodguard65", "prod-guard.py")
        self.assertTrue(pg.exec_leak(["sh", "-c", "cat /var/run/secrets/token; echo \""]))
        self.assertFalse(pg.exec_leak(["sh", "-c", "echo hi"]))
        self.assertDeny(self.sh(BAD_EXEC), BAD_EXEC)


class DirectorGuardParseError(R2Base):
    hook = "director-guard.py"

    def test_direct_work_keeps_parsed_commands(self):
        dg = load("directorguard65", "director-guard.py")
        found = dg.direct_work("Bash", {"command": "git push origin x; " + BAD_PIPE})
        self.assertTrue(any(k == "git-write" for k, _ in found), found)

    def test_direct_work_keeps_valid_pipeline_after_bad_one(self):  # mutation: `break` after unparsable.append
        dg = load("directorguard65b", "director-guard.py")
        found = dg.direct_work("Bash", {"command": BAD_PIPE + "; echo 'git push --force' | sh"})
        self.assertTrue(any(k == "git-write" for k, _ in found), found)


if __name__ == "__main__":
    unittest.main()
