"""The guard's commit/push rule: no file over the size cap gets committed or pushed."""
import json
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from helpers import FILES, fake_home, run  # noqa: E402

GUARD = os.path.join(FILES, "cc_guard.py")
BIG = "x" * 99 + "\n"  # 100 bytes a line


class GuardGit(unittest.TestCase):
    def setUp(self):
        self.home, self.env = fake_home()
        self.env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_NOSYSTEM="1")
        self.repo = os.path.join(self.home, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def put(self, name, lines):
        p = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", newline="\n") as f:  # byte counts assume LF, on Windows too
            f.write(BIG * lines)

    def bash(self, command, cwd=None):
        ev = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
              "session_id": "s1", "cwd": cwd or self.repo}
        r = run([GUARD], self.env, input=json.dumps(ev))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None
        return out["permissionDecisionReason"] if out and out.get("permissionDecision") == "deny" else None

    def test_staged_big_file_blocks_commit(self):
        self.put("big.md", 151)  # 15100 bytes: prose counts too
        self.git("add", "big.md")
        reason = self.bash('git commit -m "add docs"')
        self.assertIn("big.md (15100 bytes)", reason)
        self.assertIn("commit blocked", reason)

    def test_small_staged_file_passes(self):
        self.put("ok.py", 150)  # exactly 15000
        self.git("add", "ok.py")
        self.assertIsNone(self.bash("git commit -m ok"))

    def test_add_in_the_same_command_counts(self):
        self.put("new.py", 200)
        self.assertIn("new.py", self.bash("git add new.py && git commit -m x"))

    def test_commit_all_counts_modified_tracked(self):
        self.put("a.py", 10)
        self.git("add", "a.py")
        self.git("commit", "-qm", "a")
        self.put("a.py", 200)
        self.assertIsNone(self.bash("git commit -m x"))  # not staged, not -a: not in the commit
        self.assertIn("a.py", self.bash("git commit -am x"))
        self.assertIn("a.py", self.bash("cd .. && cd repo; git -C . commit --all -m x", cwd=self.home + "/repo"))

    def test_lock_and_build_files_exempt(self):
        self.put("package-lock.json", 300)
        self.put("dist/bundle.js", 300)
        self.git("add", "-A")
        self.assertIsNone(self.bash("git commit -m deps"))

    def test_push_checks_unpushed_commits(self):
        self.put("big.py", 200)
        self.git("add", "big.py")
        self.git("commit", "-qm", "big", "--no-verify")
        self.assertIn("push blocked", self.bash("git push origin HEAD"))
        self.env["CC_GUARD_SIZE"] = "0"
        self.assertIsNone(self.bash("git push"))

    def test_size_repos_limits_the_rule_to_matching_origins(self):
        self.put("big.py", 200)
        self.git("add", "big.py")
        self.git("commit", "-qm", "big", "--no-verify")
        self.env["CC_GUARD_SIZE_REPOS"] = r"github\.com[:/]me/"
        self.assertIn("push blocked", self.bash("git push"))  # no origin: still ours
        self.git("remote", "add", "origin", "https://gitlab.com/team/app.git")
        self.assertIsNone(self.bash("git push origin HEAD"))
        self.git("remote", "set-url", "origin", "git@github.com:me/tool.git")
        self.assertIn("push blocked", self.bash("git push origin HEAD"))

    def test_other_commands_and_dirs_ignored(self):
        self.put("big.py", 200)
        self.git("add", "big.py")
        self.assertIsNone(self.bash("git status && echo 'git commit later'"))
        self.assertIsNone(self.bash('git log -1 | grep "git push"'))
        self.assertIn("big.py", self.bash("GIT_EDITOR=true git commit"))
        self.assertIsNone(self.bash("git commit -m x", cwd=self.home))  # not a repo


if __name__ == "__main__":
    unittest.main()
