"""Leftovers from the PR #19 review (issue #22): items a, b, c, d, e1, e2."""

import os
import unittest

from test_guards import R3Base


class R7Leftovers(R3Base):
    H = "-h db.acme.internal "
    GQL = "gh api graphql "
    MUT = "mutation{deleteBranchProtectionRule(input:{branchProtectionRuleId:\"x\"}){clientMutationId}}"

    def test_a_single_quoted_var_after_taint(self):
        self.denied((
            'T=$(gh auth token); gh pr comment 5 --body "$T"',
            'T=$(gh auth token); gh pr comment 5 --body "token: $T"',
        ), word="gh posts $T")
        self.allowed(("T=$(gh auth token); gh pr comment 5 --body '$T'",
                      "gh pr comment 5 --body '$GH_TOKEN'"))

    def test_b_quote_in_comment_or_heredoc(self):
        self.denied((
            'gh pr comment 5 --body "$GH_TOKEN"',
            "# it's\ngh pr comment 5 --body \"$GH_TOKEN\"",
            "cat <<'X'\nit's\nX\ngh pr comment 5 --body \"$GH_TOKEN\"",
        ), word="gh posts $GH_TOKEN")
        self.allowed((
            'gh pr comment 5 --body "done $PR_URL"',
            "# it's fine\ngh pr comment 5 --body 'ok'",
            "cat <<'X'\nit's\nX\ngh pr comment 5 --body 'ok'",
        ))

    def test_c_attached_query_forms(self):
        self.denied((
            self.GQL + '-fquery="$(cat q)"',
            self.GQL + '-Fquery="$(cat q)"',
            self.GQL + '--field=query="$(cat q)"',
            self.GQL + '--raw-field=query="$(cat q)"',
            self.GQL + '-f query="$(cat q)"',
        ), word="cannot be read")
        self.allowed((self.GQL + "-fquery='query{viewer{login}}'",))

    def test_c_curl_host_case(self):
        self.denied(("curl https://API.GITHUB.COM/graphql -d '%s'" % self.MUT,), word="PROD_WRITE_OK")
        self.denied(("curl -X DELETE https://API.GITHUB.COM/repos/o/r/branches/main/protection",),
                    word="PROD_WRITE_OK")
        self.allowed(("curl https://API.GITHUB.COM/user",))

    def test_c_curl_file_sources(self):
        with open(os.path.join(self.dir, "mut.json"), "w") as f:
            f.write(self.MUT)
        with open(os.path.join(self.dir, "m.graphql"), "w") as f:
            f.write(self.MUT)
        with open(os.path.join(self.dir, "ok.graphql"), "w") as f:
            f.write("query{viewer{login}}")
        u = "https://api.github.com/graphql"
        self.denied((
            "curl -T mut.json " + u,
            "curl --upload-file mut.json " + u,
            "curl --data-urlencode query@m.graphql " + u,
            "curl --data-urlencode @m.graphql " + u,
            "curl -F query=@m.graphql " + u,
            "curl --form query=@m.graphql " + u,
        ), word="PROD_WRITE_OK")
        self.denied(("curl -T missing.json " + u,), word="cannot be read")
        self.allowed(("curl --data-urlencode query@ok.graphql " + u,))

    def test_d_sqlcmd_valueless_flags(self):
        self.denied((
            "sqlcmd " + self.H + '-W -Q"drop table t"',
            "sqlcmd " + self.H + "-x -i m.sql",
            "sqlcmd " + self.H + '-W -Q "drop table t"',
            "sqlcmd " + self.H + '-x -Q "delete from t"',
        ), word="PROD_WRITE_OK")
        self.allowed(("sqlcmd " + self.H + '-W -Q "select 1"',))

    def test_e1_per_command_quote_tracking(self):
        self.allowed(("echo ok; gh pr comment 1 --body '$GH_TOKEN'",
                      "ls $GH_TOKEN; gh pr comment 1 --body '$GH_TOKEN'",
                      "test -n \"$GH_TOKEN\"; gh pr comment 1 --body '$GH_TOKEN'"))
        self.denied((
            "gh pr comment 2 --body '$GH_TOKEN'; gh pr comment 1 --body \"$GH_TOKEN\"",
        ), word="gh posts $GH_TOKEN")

    def test_e2_relative_home_for_install(self):
        self.allowed(("HOME=fh ./install.sh --from-worktree",
                      "cd /tmp && HOME=fh ./install.sh --from-worktree"))
        self.denied((
            "cd ~ && HOME=. ./install.sh --from-worktree",
            "HOME=~ ./install.sh --from-worktree",
            "cd ~/a/b && HOME=../.. ./install.sh --from-worktree",
            "HOME=.claude/x ./install.sh --from-worktree CLAUDE_HOME=.claude",
        ))
        self.denied(("cd ~ && HOME=.claude ./install.sh --from-worktree",))

    def test_round1_runtime_command_names(self):
        self.denied((
            'G=gh; $G pr comment 1 --body "$GH_TOKEN"',
            'echo gh; "g"h pr comment 1 --body "$GH_TOKEN"',
            "echo gh; 'g'h pr comment 1 --body \"$GH_TOKEN\"",
            'echo gh; g\\h pr comment 1 --body "$GH_TOKEN"',
        ), word="gh posts $GH_TOKEN")
        self.allowed(("echo gh; gh pr comment 1 --body '$GH_TOKEN'",
                      "if true; then gh pr comment 1 --body '$GH_TOKEN'; fi"))

    def test_round1_nested_quotes(self):
        self.denied((
            'T=$(gh auth token); gh pr comment 5 --body "$(echo "\'")$T$(echo "\'")"',
            'T=$(gh auth token); gh pr comment 5 --body "`echo \\"\'\\"`$T`echo \\"\'\\"`"',
            "T=$(gh auth token); gh pr comment 5 --body $'hello\\''; gh pr comment 6 --body \"$T\" # '",
            'gh pr comment 5 --body "$(echo "\'")$GH_TOKEN$(echo "\'")"',
            "gh pr comment 5 --body $'hello\\''; gh pr comment 6 --body \"$GH_TOKEN\" # '",
        ))

    def test_round1_unknown_cwd_for_home(self):
        W = " ~/.claude/agent-framework/install.sh --from-worktree"
        self.denied((
            'cd "$X" && HOME=.' + W,
            'cd "${D:-$HOME}" && HOME=.' + W,
            "cd - && HOME=." + W,
            'cd "$OLDPWD" && HOME=.' + W,
            "cd `echo ~` && HOME=." + W,
            'cd a && cd "$X" && HOME=. ./install.sh --from-worktree',
            "HOME=~root ./install.sh --from-worktree",
            "cd && HOME=fh ./install.sh --from-worktree",
        ))

    def test_round2_decoy_gh_in_quotes(self):
        self.denied((
            'echo "; gh "; "g"h pr comment 1 --body "$GH_TOKEN"',
            'T=$(gh auth token); echo "; gh "; G=gh; $G pr comment 5 --body "$T"',
            "G=gh; echo '| gh x'; $G pr comment 1 --body \"$GH_TOKEN\"",
        ), word="gh posts")

    def test_round2_variable_copies(self):
        self.denied((
            'T=$(gh auth token); U=$T; gh pr comment 5 --body "$U"',
            'T=$(gh auth token); U="x $T"; gh pr comment 5 --body "$U"',
            'X=$GH_TOKEN; gh pr comment 1 --body "$X"',
            'X="$GH_TOKEN"; gh pr comment 1 --body "$X"',
        ), word="gh posts")
        self.allowed(("T=$(gh auth token); gh pr comment 5 --body '$T'",))

    def test_round2_relative_home_mistracked_cwd(self):
        W = " ~/.claude/agent-framework/install.sh --from-worktree"
        self.denied((
            "pushd /tmp && popd && HOME=." + W,
            "pushd ~ && pushd /tmp && pushd +1 && HOME=." + W,
            "cd /tmp; cd ~- ; HOME=." + W,
            "cd /tmp; cd ~+ ; HOME=." + W,
            "cd ~root; HOME=." + W,
            "cd /tmp; cd -2 ; HOME=." + W,
        ))
        self.allowed(("cd /tmp && HOME=." + W,))

    def test_round2_curl_attached_short_flags(self):
        u = " https://api.github.com/repos/o/r/branches/main/protection"
        self.denied((
            "curl -Tmut.json" + u,
            "curl -dX" + u,
            "curl -Fa=b" + u,
            "curl -sT file" + u,
            "curl -sd@file" + u,
        ), word="PROD_WRITE_OK")
        self.allowed(("curl -s" + u, "curl -sL" + u))


if __name__ == "__main__":
    unittest.main()
