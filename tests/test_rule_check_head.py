"""The rule check copies in this repo check the commit the run was started for. No network.

Marketplace review, Dec 15, 2026 (omacom/omarchy-plugin-marketplace#17977). The HeadBinding and
MergeGate cases are the ones in rickbacci/grokbot-sync tests/test_rule_check.py."""
import contextlib, importlib.util, io, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rc = load("rule_check", ".github/rule-check/rule_check.py")
mp = load("merge_pr", "scripts/merge_pr.py")
SHA = "a" * 40
OTHER = "b" * 40
BASE = "c" * 40


class HeadBinding(unittest.TestCase):
    """PR mode checks the commit the run was started for, not whatever the pull request shows now.
    Marketplace review, Dec 15, 2026: a run could be credited to a commit whose files it never checked.
    No network."""
    REPO = "rickbacci/yagi"
    CLEAN = [{"filename": "README.md", "status": "modified", "patch": "@@ -1 +1 @@\n+hello"}]
    # A planted bad change that only the moved-to head carries.
    BAD = [{"filename": ".github/workflows/deploy.yml", "status": "added", "patch": "@@ -0,0 +1 @@\n+  run: kamal deploy"}]

    def pr(self, head):
        return {"body": "Root here. change", "html_url": "pr", "user": {"login": "rickbacci"},
                "head": {"ref": "feat/x", "sha": head}, "base": {"ref": "main", "sha": BASE}}

    def run_pr(self, heads, event=None, arg_head=None, compare_files=None):
        """heads: the pull request head sha each read of the pull request returns, in order.
        Returns (exit code, output, paths read)."""
        import json, os, tempfile
        reads, paths = {"pr": 0}, []
        files_by_head = compare_files or {SHA: self.CLEAN, OTHER: self.BAD}

        def fake(path, paginate=False):
            paths.append(path)
            if path == f"repos/{self.REPO}/pulls/7":
                i = min(reads["pr"], len(heads) - 1)
                reads["pr"] += 1
                return self.pr(heads[i])
            if "/compare/" in path:
                head = path.rsplit("...")[1]
                return {"files": files_by_head[head], "total_commits": 1,
                        "commits": [{"sha": head, "commit": {"author": {"email": "rickbacci@gmail.com"}}}]}
            if "/comments?" in path:
                return []
            raise AssertionError(f"unexpected API read {path}")

        argv = ["pr", "--repo", self.REPO, "--pr", "7"] + (["--head", arg_head] if arg_head is not None else [])
        saved = {k: os.environ.get(k) for k in ("GITHUB_EVENT_PATH", "GITHUB_STEP_SUMMARY")}
        orig = rc.gh_api
        with tempfile.TemporaryDirectory() as d:
            summary = Path(d) / "summary.md"
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
            if event is None:
                os.environ.pop("GITHUB_EVENT_PATH", None)
            else:
                ev = Path(d) / "event.json"
                ev.write_text(json.dumps(event))
                os.environ["GITHUB_EVENT_PATH"] = str(ev)
            rc.gh_api = fake
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    code = rc.main(argv)
            finally:
                rc.gh_api = orig
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            self.summary = summary.read_text() if summary.exists() else ""
        return code, buf.getvalue(), paths

    def event(self, head):
        return {"pull_request": {"number": 7, "head": {"sha": head}, "base": {"sha": BASE}}}

    def test_unchanged_head_passes_and_records_the_checked_sha(self):
        code, out, paths = self.run_pr([SHA, SHA, SHA], event=self.event(SHA), arg_head=SHA)
        self.assertEqual(code, 0, out)
        self.assertIn(f"CHECKED_HEAD: {SHA}", out)
        self.assertIn(f"checked head `{SHA}`", self.summary)
        self.assertIn(f"repos/{self.REPO}/compare/{BASE}...{SHA}", paths)

    def test_planted_head_moves_while_reading_is_not_checked(self):
        """Planted failure: the run starts for SHA, and the head is OTHER by the end."""
        code, out, paths = self.run_pr([SHA, OTHER], event=self.event(SHA), arg_head=SHA)
        self.assertEqual(code, 2, out)
        self.assertIn(f"head moved from {SHA} to {OTHER}", out)
        self.assertNotIn("RESULT: PASS", out)

    def test_planted_head_moved_before_start_reads_no_files_of_either_head(self):
        """Planted failure: the run was started for SHA, but the head is already OTHER when it starts.
        The old checker read OTHER's files and the result was credited to SHA."""
        code, out, paths = self.run_pr([OTHER, OTHER], event=self.event(SHA), arg_head=SHA)
        self.assertEqual(code, 2, out)
        self.assertFalse(any("/compare/" in p for p in paths), paths)

    def test_event_head_is_used_when_no_head_argument_is_given(self):
        code, out, paths = self.run_pr([SHA, OTHER], event=self.event(SHA))
        self.assertEqual(code, 2, out)
        self.assertIn(f"compare/{BASE}...{SHA}", " ".join(paths))
        self.assertNotIn(f"compare/{BASE}...{OTHER}", " ".join(paths))

    def test_reads_never_use_the_mutable_pull_request_files_or_commits(self):
        _, _, paths = self.run_pr([SHA, SHA, SHA], event=self.event(SHA), arg_head=SHA)
        self.assertFalse(any("/pulls/7/files" in p or "/pulls/7/commits" in p for p in paths), paths)

    def test_issue_comment_run_pins_the_head_read_at_its_start(self):
        """An issue_comment event carries no head, so the head read at the start is the pinned one."""
        code, out, paths = self.run_pr([SHA, OTHER], event={"issue": {"number": 7}}, arg_head="")
        self.assertEqual(code, 2, out)
        self.assertIn(f"compare/{BASE}...{SHA}", " ".join(paths))
        code, out, _ = self.run_pr([SHA, SHA, SHA], event={"issue": {"number": 7}}, arg_head="")
        self.assertEqual(code, 0, out)

    def test_bad_head_argument_is_not_checked(self):
        code, out, _ = self.run_pr([SHA], event=self.event(SHA), arg_head="abc")
        self.assertEqual(code, 2, out)

    def test_truncated_compare_is_not_checked(self):
        orig = rc.gh_api
        rc.gh_api = lambda path, paginate=False: {"files": [{"filename": f"f{i}"} for i in range(300)], "commits": []}
        try:
            with self.assertRaises(rc.GhError):
                rc.pinned_changes(self.REPO, BASE, SHA)
        finally:
            rc.gh_api = orig

    def test_caller_workflow_passes_the_event_head(self):
        text = (ROOT / ".github" / "workflows" / "rule-check.yml").read_text()
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", text)
        self.assertIn('--head "$HEAD_SHA"', text)


SUITE = 501


def trusted_run(event="pull_request_target", path=".github/workflows/rule-check.yml", repo="rickbacci/x",
               number=1, head=SHA, head_branch="feature", suite=SUITE, run_head=SHA):
    """head is the head the pull_requests list shows (the pull request's current head);
    run_head is the workflow run's own head_sha."""
    return {"id": 9000 + suite, "check_suite_id": suite, "event": event, "path": path,
            "head_branch": head_branch, "head_sha": run_head, "repository": {"full_name": repo},
            "pull_requests": [{"number": number, "head": {"sha": head}}] if event != "issue_comment" else []}


def provenance(path, runs_by_suite, repo_default="main", pr=None):
    """Answer the provenance lookups, or None when path is not one of them."""
    if "/actions/runs?check_suite_id=" in path:
        suite = int(path.rsplit("=", 1)[1])
        runs = [w for w in runs_by_suite if w["check_suite_id"] == suite]
        return {"total_count": len(runs), "workflow_runs": runs}
    return None


RICH = {"login": "rickbacci"}


class MergeGate(unittest.TestCase):
    def c(self, body, when="2026-12-14T01:00:00Z", i=1, login="rickbacci", updated=None):
        return {"body": body, "created_at": when, "updated_at": updated or when, "id": i,
                "html_url": "u", "user": {"login": login}}

    def approve(self, **kw):
        return self.c(f"Argus review: APPROVE\nHead checked: {SHA}", **kw)

    def pr(self, **kw):
        d = {"state": "open", "merged": False, "draft": False, "head": {"sha": SHA}, "base": {"ref": "main"}}
        d.update(kw)
        return d

    GREEN = [{"name": "rule-check", "status": "completed", "conclusion": "success", "head_sha": SHA,
              "check_suite": {"id": SUITE}},
             {"name": "test", "status": "completed", "conclusion": "success", "head_sha": SHA}]

    def decide(self, pr, checks, comments, files=(), repo="rickbacci/x", workflow_runs=None):
        runs_by_suite = [trusted_run(repo=repo)] if workflow_runs is None else workflow_runs

        def fake(path, paginate=False):
            if path.endswith("/files?per_page=100"):
                return list(files)
            got = provenance(path, runs_by_suite)
            if got is not None:
                return got
            if path == f"repos/{repo}":
                return {"default_branch": "main"}
            if "/pulls/" in path:
                return pr
            if "check-runs" in path:
                return [{"check_runs": checks}]
            if path.endswith("/status"):
                return {"statuses": []}
            return comments
        orig = mp.api
        mp.api = fake
        try:
            return mp.decide(repo, 1, SHA)
        finally:
            mp.api = orig

    def test_allows_green_and_approved(self):
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve()])[0], 0)

    def test_outsider_approve_naming_head_is_refused(self):
        code, lines = self.decide(self.pr(), self.GREEN, [self.approve(login="someone-else")])
        self.assertEqual(code, 1)
        self.assertTrue(any("no \"Argus review:\" comment by rickbacci" in l for l in lines), lines)

    def test_outsider_changes_does_not_override_rickbacci_approve(self):
        late = self.c(f"Argus review: CHANGES\nHead checked: {SHA}", when="2026-12-14T05:00:00Z", i=2, login="outsider")
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), late])[0], 0)

    def test_edited_approve_is_ignored(self):
        self.assertEqual(self.decide(self.pr(), self.GREEN,
                                     [self.approve(updated="2026-12-14T02:00:00Z")])[0], 1)

    def test_edited_changes_still_counts(self):
        ch = self.c(f"Argus review: CHANGES\nHead checked: {SHA}", when="2026-12-14T03:00:00Z", i=2,
                    updated="2026-12-14T04:00:00Z")
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), ch])[0], 1)

    def test_requires_a_rule_check_run(self):
        code, lines = self.decide(self.pr(), self.GREEN[1:], [self.approve()])
        self.assertEqual(code, 1)
        self.assertTrue(any("no rule-check run" in l for l in lines), lines)

    def test_skipped_and_neutral_do_not_pass(self):
        for concl in ("skipped", "neutral"):
            checks = self.GREEN + [{"name": "lint", "status": "completed", "conclusion": concl, "head_sha": SHA}]
            self.assertEqual(self.decide(self.pr(), checks, [self.approve()])[0], 1, concl)

    def test_runs_on_another_sha_do_not_count(self):
        checks = self.GREEN + [{"name": "lint", "status": "completed", "conclusion": "failure", "head_sha": OTHER}]
        self.assertEqual(self.decide(self.pr(), checks, [self.approve()])[0], 0)
        other_head_green = [dict(r, head_sha=OTHER) for r in self.GREEN]
        self.assertEqual(self.decide(self.pr(), other_head_green, [self.approve()])[0], 1)

    def test_refuses_draft_and_other_base(self):
        self.assertEqual(self.decide(self.pr(draft=True), self.GREEN, [self.approve()])[0], 1)
        self.assertEqual(self.decide(self.pr(base={"ref": "release"}), self.GREEN, [self.approve()])[0], 1)
        self.assertEqual(self.decide(self.pr(base={"ref": "master"}), self.GREEN, [self.approve()])[0], 0)

    RECORD = f"Richard merges this.\nHead checked: {SHA}\nRoot: \"yes\" at 10 PM ET"

    def test_grokbot_protected_needs_record(self):
        files = [{"filename": "checks/merge_pr.py"}]
        code, lines = self.decide(self.pr(), self.GREEN, [self.approve()], files, repo="rickbacci/grokbot-sync")
        self.assertEqual(code, 1)
        self.assertTrue(any("is missing" in l for l in lines), lines)
        rec = self.c(self.RECORD, when="2026-12-14T02:00:00Z", i=3)
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), rec], files, repo="rickbacci/grokbot-sync")[0], 0)
        early = self.c(self.RECORD, when="2026-12-14T00:30:00Z", i=3)
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), early], files, repo="rickbacci/grokbot-sync")[0], 1)
        edited = self.c(self.RECORD, when="2026-12-14T02:00:00Z", i=3, updated="2026-12-14T02:30:00Z")
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), edited], files, repo="rickbacci/grokbot-sync")[0], 1)
        forged = self.c(self.RECORD, when="2026-12-14T02:00:00Z", i=3, login="outsider")
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), forged], files, repo="rickbacci/grokbot-sync")[0], 1)

    def test_other_repo_protected_paths_need_no_record(self):
        files = [{"filename": ".github/workflows/ci.yml"}]
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve()], files)[0], 0)

    def test_grokbot_unprotected_needs_no_record(self):
        files = [{"filename": "tools/rule_check/rule_check.py"}]
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve()], files, repo="rickbacci/grokbot-sync")[0], 0)

    def test_planted_playbook_paths_with_no_record_refuse(self):
        """Planted failure: a grokbot-sync pull request touching playbook/ or grokbot/playbook/,
        green checks, current APPROVE, no record, is refused by tools/rule_check/merge_pr.py."""
        for path in ("playbook/x.md", "grokbot/playbook/SKILL.md"):
            with self.subTest(path=path):
                code, lines = self.decide(self.pr(), self.GREEN, [self.approve()], [{"filename": path}],
                                          repo="rickbacci/grokbot-sync")
                self.assertEqual(code, 1, lines)
                self.assertIn(f'touches protected files: {path}. The record "Richard merges this." is missing.',
                              "\n".join(lines))
        renamed = [{"filename": "notes/old.md", "previous_filename": "grokbot/playbook/SKILL.md"}]
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve()], renamed,
                                     repo="rickbacci/grokbot-sync")[0], 1)
        rec = self.c(self.RECORD, when="2026-12-14T02:00:00Z", i=3)
        self.assertEqual(self.decide(self.pr(), self.GREEN, [self.approve(), rec],
                                     [{"filename": "playbook/x.md"}], repo="rickbacci/grokbot-sync")[0], 0)

    def rc_check(self, suite=SUITE, **kw):
        d = {"name": "rule-check", "status": "completed", "conclusion": "success", "head_sha": SHA,
             "check_suite": {"id": suite}}
        d.update(kw)
        return d

    def gate(self, checks, workflow_runs):
        return self.decide(self.pr(), checks, [self.approve()], workflow_runs=workflow_runs)

    def test_trusted_pull_request_target_rule_check_allows(self):
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run()])
        self.assertEqual(code, 0, lines)
        self.assertIn("trusted pull_request_target run", "\n".join(lines))

    def test_planted_forged_rule_check_from_pull_request_run_refuses(self):
        """Planted failure: a same-name rule-check produced by the pull request's own workflow."""
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run(event="pull_request")])
        self.assertEqual(code, 1, lines)
        self.assertIn("came from a pull_request run", "\n".join(lines))

    def test_planted_rule_check_from_wrong_workflow_path_refuses(self):
        """Planted failure: a pull_request_target run of some other workflow that names its job rule-check."""
        code, lines = self.gate([self.rc_check(), self.GREEN[1]],
                                [trusted_run(path=".github/workflows/fake.yml")])
        self.assertEqual(code, 1, lines)
        self.assertIn("came from .github/workflows/fake.yml", "\n".join(lines))

    def test_rule_check_linked_to_another_pull_request_refuses(self):
        other_pr = trusted_run(number=2)
        self.assertEqual(self.gate([self.rc_check(), self.GREEN[1]], [other_pr])[0], 1)

    def test_pull_requests_list_head_is_not_the_binding(self):
        """The list shows the pull request's current head, which can differ from the head the run
        checked (yagi run 49655400211 ran on b12579a1 but lists e8de008e). The binding is the
        check run's and the workflow run's head_sha, so a different list head still passes."""
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run(head=OTHER)])
        self.assertEqual(code, 0, lines)

    def test_check_run_head_sha_differing_from_reviewed_head_refuses(self):
        code, lines = self.gate([self.rc_check(head_sha=OTHER), self.GREEN[1]], [trusted_run()])
        self.assertEqual(code, 1, lines)

    def test_check_run_without_head_sha_refuses(self):
        bare = self.rc_check()
        del bare["head_sha"]
        self.assertEqual(self.gate([bare, self.GREEN[1]], [trusted_run()])[0], 1)

    def test_workflow_run_head_sha_differing_from_reviewed_head_refuses(self):
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run(run_head=OTHER)])
        self.assertEqual(code, 1, lines)
        self.assertIn("workflow run is on", "\n".join(lines))

    def test_planted_rule_check_credited_to_a_commit_it_did_not_check_refuses(self):
        """Planted failure (marketplace review, Dec 15, 2026): a successful trusted rule-check whose run
        and check run sit on an earlier head, while the reviewed head is SHA. The merge gate binds
        both head_sha values to the reviewed head, so the earlier run cannot vouch for SHA."""
        stale = dict(self.rc_check(), head_sha=OTHER)
        code, lines = self.gate([stale, self.GREEN[1]], [trusted_run(run_head=OTHER)])
        self.assertEqual(code, 1, lines)
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run(run_head=OTHER)])
        self.assertEqual(code, 1, lines)
        self.assertIn("workflow run is on", "\n".join(lines))

    def test_rule_check_from_another_repository_refuses(self):
        code, lines = self.gate([self.rc_check(), self.GREEN[1]], [trusted_run(repo="someone/else")])
        self.assertEqual(code, 1, lines)

    def test_rule_check_without_a_check_suite_refuses(self):
        bare = {"name": "rule-check", "status": "completed", "conclusion": "success", "head_sha": SHA}
        self.assertEqual(self.gate([bare, self.GREEN[1]], [trusted_run()])[0], 1)
        self.assertEqual(self.gate([self.rc_check(), self.GREEN[1]], [])[0], 1)

    def test_planted_rule_check_from_issue_comment_run_refuses(self):
        """Planted failure: an issue_comment run is not tied to the pull request or its head."""
        for branch in ("main", "feature"):
            code, lines = self.gate([self.rc_check(), self.GREEN[1]],
                                    [trusted_run(event="issue_comment", head_branch=branch)])
            self.assertEqual(code, 1, lines)
            self.assertIn("came from a issue_comment run, not pull_request_target", "\n".join(lines))

    def test_trusted_rule_check_beside_a_forged_one_allows(self):
        checks = [self.rc_check(), self.rc_check(suite=502), self.GREEN[1]]
        runs = [trusted_run(event="pull_request"), trusted_run(suite=502)]
        self.assertEqual(self.gate(checks, runs)[0], 0)

class CopiesMatchTheBranch(unittest.TestCase):
    def test_merge_script_is_the_reviewed_canonical_copy(self):
        import subprocess
        blob = subprocess.run(["git", "hash-object", "scripts/merge_pr.py"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        self.assertEqual(blob, "416c2c4cfb807770284184e12be7d36ae41de425")


if __name__ == "__main__":
    unittest.main()
