"""scripts/merge_pr.py picks the latest Argus verdict and refuses a bad head. No network."""
import importlib.util, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("merge_pr", Path(__file__).resolve().parent / "scripts" / "merge_pr.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)
SHA = "a" * 40


def verdict(word, when, i, login="rickbacci"):
    return {"body": f"Argus review: {word}\nHead checked: {SHA}", "created_at": when, "updated_at": when,
            "id": i, "user": {"login": login}}


class MergeScript(unittest.TestCase):
    def test_latest_verdict_wins(self):
        vs = mp.verdicts([verdict("APPROVE", "1", 1), verdict("CHANGES", "2", 2)])
        self.assertEqual(vs[-1][2], "CHANGES")

    def test_outsider_verdict_is_ignored(self):
        vs = mp.verdicts([verdict("CHANGES", "1", 1), verdict("APPROVE", "2", 2, login="someone-else")])
        self.assertEqual([v[2] for v in vs], ["CHANGES"])

    def test_short_head_is_refused(self):
        self.assertEqual(mp.main(["--pr", "1", "--head", "abc", "--dry-run"]), 1)


if __name__ == "__main__":
    unittest.main()
