"""scripts/merge_pr.py picks the latest Argus verdict and refuses a bad head. No network."""
import importlib.util, unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("merge_pr", Path(__file__).resolve().parent / "scripts" / "merge_pr.py")
mp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mp)
SHA = "a" * 40


class MergeScript(unittest.TestCase):
    def test_latest_verdict_wins(self):
        vs = mp.verdicts([
            {"body": f"Argus review: APPROVE\nHead checked: {SHA}", "created_at": "1", "id": 1},
            {"body": f"Argus review: CHANGES\nHead checked: {SHA}", "created_at": "2", "id": 2}])
        self.assertEqual(vs[-1][2], "CHANGES")

    def test_short_head_is_refused(self):
        self.assertEqual(mp.main(["--pr", "1", "--head", "abc", "--dry-run"]), 1)


if __name__ == "__main__":
    unittest.main()
