import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from gitlab_migrator.gitaly import reconstruct


class IncrementalBundleTests(unittest.TestCase):
    def _git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def test_reconstructs_full_then_incremental_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            env = os.environ.copy()
            env.update({"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"})
            subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
            (work / "file.txt").write_text("first\n")
            subprocess.run(["git", "add", "file.txt"], cwd=work, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "first"], cwd=work, env=env, check=True, capture_output=True)
            first = self._git(work, "rev-parse", "HEAD")

            payload = root / "payload" / "default" / "@hashed" / "aa" / "bb" / ("a" * 64 + ".git") / "backup-1"
            payload.mkdir(parents=True)
            first_bundle = payload / "001.bundle"
            subprocess.run(["git", "bundle", "create", str(first_bundle), "refs/heads/main"],
                           cwd=work, check=True, capture_output=True)

            (work / "file.txt").write_text("first\nsecond\n")
            subprocess.run(["git", "add", "file.txt"], cwd=work, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "second"], cwd=work, env=env, check=True, capture_output=True)
            second = self._git(work, "rev-parse", "HEAD")
            second_bundle = payload / "002.bundle"
            subprocess.run(["git", "bundle", "create", str(second_bundle),
                            "refs/heads/main", "^" + first],
                           cwd=work, check=True, capture_output=True)
            # GitLab's refs snapshot can include HEAD. It is a pseudo-ref,
            # not an ordinary ref returned by git show-ref.
            (payload / "002.refs").write_text(
                f"{second} refs/heads/main\n{second} HEAD\n"
            )

            repos = reconstruct(root / "payload", root / "bare")
            self.assertEqual(len(repos), 1)
            actual = self._git(repos[0], "rev-parse", "refs/heads/main")
            self.assertEqual(actual, second)


if __name__ == "__main__":
    unittest.main()
