#!/usr/bin/env python3
"""Squash-merge a pull request only when it is safe by the playbook's merge gate.

Refuses unless all of these hold:
- the pull request is open, not a draft, and targets main (or master);
- --head is its current head;
- every check run and commit status on that head succeeded (only "success" counts;
  skipped and neutral do not), and a check run named "rule-check" exists and succeeded;
- that rule-check result is trusted: its check suite belongs to a workflow run of
  .github/workflows/rule-check.yml in this repository, triggered by pull_request_target,
  and both the check run's head_sha and the workflow run's head_sha are the reviewed head.
  The run's pull_requests list is used only to confirm the pull request number, never the
  head, because it shows each pull request's current head and is not necessarily the pull
  request that triggered the run. A rule-check from a pull_request run comes from the pull
  request's own workflow file, and one from an issue_comment run sits on the default
  branch's commit, not the pull request head, so neither counts. Marketplace review,
  Dec 15, 2026;
- the latest "Argus review:" verdict is an unedited APPROVE whose "Head checked:" line
  names the current head, posted by the login in VERDICT_LOGIN;
- in rickbacci/grokbot-sync, a pull request that touches playbook/, grokbot/playbook/, checks/,
  .github/workflows/ or docs/REQUIRED-CHECKS.md also has an unedited "Richard merges this." record naming the
  head, posted strictly after that APPROVE.
- right before the merge call, the head and the rickbacci "Argus review:" comments are
  re-read; a moved head or a changed, edited or new review comment refuses.

VERDICT_LOGIN is rickbacci because every bot, Argus included, posts through that account.
The login check blocks outsiders, not other bots.

Then runs: gh pr merge N --squash --match-head-commit <head> --author-email rickbacci@gmail.com
It never pushes, force-pushes or deletes a branch. grokbot-sync keeps checks/merge_pr.py,
which also deletes the merged branch and updates the read checkout.

Canonical copy: rickbacci/grokbot-sync tools/rule_check/merge_pr.py. Other repos carry it
as scripts/merge_pr.py.

Usage: python3 scripts/merge_pr.py --pr N --head <40-char sha> [--repo owner/name] [--dry-run]
Exit 0 merged (or would merge, with --dry-run), 1 refused, 2 not checked (never a pass).
"""
import argparse, json, re, subprocess, sys
from datetime import datetime

TICK = chr(96)
HEAD_RE = re.compile(r"^[0-9a-fA-F]{40}$")
ARGUS_LINE = re.compile(r"^Argus review:\s*(.*?)\s*$")
HEAD_LINE = re.compile(r"^Head checked:\s*" + TICK + r"?([0-9a-fA-F]{40})" + TICK + r"?\s*$")
RECORD_LINE = "Richard merges this."
VERDICT_LOGIN = "rickbacci"
AUTHOR_EMAIL = "rickbacci@gmail.com"
RULE_CHECK = "rule-check"
GROKBOT = "rickbacci/grokbot-sync"
PROTECTED = ("playbook/", "grokbot/playbook/", "checks/", ".github/workflows/", "docs/REQUIRED-CHECKS.md")
BASES = ("main", "master")


def gh(args):
    p = subprocess.run(["gh"] + args, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr.strip()


def api(path, paginate=False):
    code, out, err = gh(["api"] + (["--paginate", "--slurp"] if paginate else []) + [path])
    if code != 0:
        raise RuntimeError(f"{path}: {err[:200]}")
    data = json.loads(out or "null")
    if paginate:
        flat = []
        for page in data:
            flat.extend(page if isinstance(page, list) else [page])
        return flat
    return data


def when(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def edited(c):
    created, updated = when(c.get("created_at")), when(c.get("updated_at"))
    return created is not None and updated is not None and updated > created


def body_lines(c):
    return (c.get("body") or "").replace("\r", "").lstrip("\ufeff \t\n").splitlines()


def login_of(c):
    return ((c.get("user") or {}).get("login") or "").lower()


def verdicts(comments):
    """Verdicts posted by VERDICT_LOGIN, in time order:
    (created, id, verdict or None, named head or None, url, created datetime).
    Edited APPROVEs are dropped, as the existing gate does; an edited CHANGES still counts."""
    found = []
    for c in comments:
        if login_of(c) != VERDICT_LOGIN:
            continue
        lines = body_lines(c)
        if not lines or not lines[0].startswith("Argus review:"):
            continue
        m = ARGUS_LINE.match(lines[0])
        v = m.group(1) if m and m.group(1) in ("APPROVE", "CHANGES") else None
        h = HEAD_LINE.match(lines[1].strip()).group(1).lower() if len(lines) > 1 and HEAD_LINE.match(lines[1].strip()) else None
        if v == "APPROVE" and edited(c):
            continue
        found.append((c.get("created_at", ""), c.get("id", 0), v, h, c.get("html_url", ""), when(c.get("created_at"))))
    found.sort(key=lambda x: (x[0], x[1]))
    return found


def checks_state(repo, sha, number=None):
    """(ok, detail). Only check runs whose head_sha is sha count, and only "success" passes."""
    runs = []
    for page in api(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", paginate=True):
        runs += page.get("check_runs", []) if isinstance(page, dict) else []
    runs = [r for r in runs if (r.get("head_sha") or sha).lower() == sha.lower()]
    statuses = api(f"repos/{repo}/commits/{sha}/status").get("statuses", [])
    if not runs and not statuses:
        return False, "no CI checks found on the head"
    bad = [f"{r['name']} ({r.get('status')}/{r.get('conclusion')})" for r in runs
           if r.get("status") != "completed" or r.get("conclusion") != "success"]
    bad += [f"{s['context']} ({s.get('state')})" for s in statuses if s.get("state") != "success"]
    names = [r["name"] for r in runs] + [s["context"] for s in statuses]
    if bad:
        return False, "not green: " + ", ".join(bad)
    trusted, why = trusted_rule_check(repo, number, sha, runs)
    if not trusted:
        return False, why
    return True, f"{len(names)} check(s) green: " + ", ".join(names) + f"; {why}"


RULE_CHECK_PATH = ".github/workflows/rule-check.yml"
TRUSTED_EVENT = "pull_request_target"


def workflow_path(run):
    path = run.get("path") or ""
    return path.split("@", 1)[0]


def trusted_rule_check(repo, number, sha, runs):
    """(ok, detail). At least one successful rule-check run on sha must come from the trusted
    workflow: a pull_request_target run of .github/workflows/rule-check.yml in this repository,
    linked to this pull request, whose head_sha is the reviewed head."""
    named = [r for r in runs if r.get("name") == RULE_CHECK]
    if not named:
        return False, f"no {RULE_CHECK} run on the head"
    reasons = []
    for r in named:
        if r.get("status") != "completed" or r.get("conclusion") != "success":
            reasons.append(f"{RULE_CHECK} is {r.get('status')}/{r.get('conclusion')}")
            continue
        # Binding to the reviewed head, part 1: the check run itself must be on that head.
        # checks_state already keeps only check runs on sha; this repeats it explicitly and
        # refuses a check run that carries no head_sha.
        check_head = (r.get("head_sha") or "").lower()
        if check_head != sha.lower():
            reasons.append(f"{RULE_CHECK} check run is on {check_head or 'an unknown head'}, not the reviewed head {sha.lower()}")
            continue
        suite = (r.get("check_suite") or {}).get("id")
        if not suite:
            reasons.append(f"{RULE_CHECK} has no check suite, so its workflow run is unknown")
            continue
        found = api(f"repos/{repo}/actions/runs?check_suite_id={suite}")
        wrs = found.get("workflow_runs", []) if isinstance(found, dict) else []
        wrs = [w for w in wrs if w.get("check_suite_id") == suite]
        if len(wrs) != 1:
            reasons.append(f"{RULE_CHECK} check suite {suite} matches {len(wrs)} workflow runs")
            continue
        w = wrs[0]
        event = w.get("event")
        if event != TRUSTED_EVENT:
            reasons.append(f"{RULE_CHECK} came from a {event} run, not pull_request_target")
            continue
        if workflow_path(w) != RULE_CHECK_PATH:
            reasons.append(f"{RULE_CHECK} came from {workflow_path(w) or 'an unknown workflow'}, not {RULE_CHECK_PATH}")
            continue
        owner = ((w.get("repository") or {}).get("full_name") or "").lower()
        if owner != repo.lower():
            reasons.append(f"{RULE_CHECK} workflow run belongs to {owner or 'an unknown repository'}, not {repo}")
            continue
        # Binding to the reviewed head, part 2: the workflow run's own head_sha.
        run_head = (w.get("head_sha") or "").lower()
        if run_head != sha.lower():
            reasons.append(f"{RULE_CHECK} workflow run is on {run_head or 'an unknown head'}, not the reviewed head {sha.lower()}")
            continue
        # The pull_requests list only confirms the pull request number. Its head SHAs are each
        # pull request's current head, and GitHub says the list is not necessarily the pull
        # request that triggered the run, so the list's heads are never compared (Argus, #61).
        linked = [p for p in (w.get("pull_requests") or []) if isinstance(p, dict) and p.get("number") == number]
        if not linked:
            reasons.append(f"{RULE_CHECK} pull_request_target run is not linked to pull request {number}")
            continue
        return True, f"{RULE_CHECK} is from the trusted pull_request_target run of {RULE_CHECK_PATH} on the reviewed head"
    return False, f"no trusted {RULE_CHECK} result on the head: " + "; ".join(reasons)


def is_protected(path):
    return any(path.startswith(p) if p.endswith("/") else path == p for p in PROTECTED)


def record_state(comments, head, approve_at, paths):
    """None when an unedited record for head was posted strictly after approve_at, else the refusal."""
    where = "touches protected files: " + ", ".join(paths) + "."
    best = None
    for c in comments:
        if login_of(c) != VERDICT_LOGIN:
            continue
        lines = body_lines(c)
        if not lines or lines[0] != RECORD_LINE:
            continue
        m = HEAD_LINE.match(lines[1].strip()) if len(lines) > 1 else None
        if not m or m.group(1).lower() != head:
            best = best or "names a different head"
            continue
        created = when(c.get("created_at"))
        if edited(c):
            best = "was edited"
        elif created is None or approve_at is None:
            return f"REFUSE: {where} The record's time cannot be read. Not merged."
        elif created > approve_at:
            return None
        else:
            best = "was not posted after the APPROVE"
    if best:
        return f"REFUSE: {where} The record {best}. Not merged."
    return f'REFUSE: {where} The record "{RECORD_LINE}" is missing. Not merged.'


def decide(repo, number, head):
    """(exit, lines). exit 0 means the merge is allowed."""
    pr = api(f"repos/{repo}/pulls/{number}")
    current = ((pr.get("head") or {}).get("sha") or "").lower()
    if current != head.lower():
        return 1, [f"REFUSE: pull request {number} head is {current}, not {head}. Not merged."]
    if pr.get("state") != "open" or pr.get("merged"):
        return 1, [f"REFUSE: pull request {number} is not open. Not merged."]
    if pr.get("draft"):
        return 1, [f"REFUSE: pull request {number} is a draft. Not merged."]
    base = (pr.get("base") or {}).get("ref", "")
    if base not in BASES:
        return 1, [f"REFUSE: pull request {number} targets {base}, not main. Not merged."]
    lines = []
    ok, detail = checks_state(repo, current, number)
    lines.append(("checks: " if ok else "REFUSE: checks ") + detail)
    comments = api(f"repos/{repo}/issues/{number}/comments?per_page=100", paginate=True)
    decide.seen_reviews = review_fingerprint(comments)
    vs = verdicts(comments)
    approve_at = None
    approved = False
    if not vs:
        lines.append(f'REFUSE: no "Argus review:" comment by {VERDICT_LOGIN} on the pull request.')
    else:
        _, _, v, h, url, approve_at = vs[-1]
        if v != "APPROVE":
            lines.append(f"REFUSE: the latest Argus verdict is {v or 'not in the right form'} ({url}).")
        elif h != current:
            lines.append(f"REFUSE: the latest APPROVE names {h or 'no head'}, not the current head {current} ({url}).")
        else:
            lines.append(f"Argus: APPROVE by {VERDICT_LOGIN} names the current head ({url}).")
            approved = True
    record_ok = True
    if repo.lower() == GROKBOT:
        files = api(f"repos/{repo}/pulls/{number}/files?per_page=100", paginate=True)
        paths = sorted({p for f in files for p in (f.get("filename"), f.get("previous_filename")) if p and is_protected(p)})
        if paths:
            problem = record_state(comments, current, approve_at if approved else None, paths)
            if problem:
                lines.append(problem)
                record_ok = False
            else:
                lines.append("Protected files changed; Richard's record is present.")
    return (0 if ok and approved and record_ok else 1), lines


def review_fingerprint(comments):
    """Every rickbacci comment starting "Argus review:" or "Richard merges this.",
    as (id, created, updated, body), in order. The records count too, so a record
    that is added, edited or removed after it was checked refuses the merge."""
    out = []
    for c in comments if isinstance(comments, list) else []:
        if not isinstance(c, dict) or login_of(c) != VERDICT_LOGIN:
            continue
        body = c.get("body")
        if isinstance(body, str) and body.lstrip("\ufeff \t\r\n").startswith(("Argus review:", RECORD_LINE)):
            out.append((c.get("id"), c.get("created_at"), c.get("updated_at"), body))
    return sorted(out, key=lambda x: (str(x[1]), str(x[0])))


def recheck_before_merge(repo, number, head, seen_reviews):
    """(exit, line). Exit 0 only when the head is unchanged and the rickbacci "Argus review:"
    comments are exactly the ones validated earlier. Exit 2 when GitHub cannot be re-read."""
    pr = api(f"repos/{repo}/pulls/{number}")
    now_head = ((pr.get("head") or {}).get("sha") or "") if isinstance(pr, dict) else ""
    if not HEAD_RE.match(now_head):
        return 2, "NOT CHECKED: the pull request head cannot be re-read before the merge. Not a pass. Not merged."
    if now_head.lower() != head.lower():
        return 1, f"REFUSE: pull request {number} head changed to {now_head} before the merge, not {head}. Not merged."
    comments = api(f"repos/{repo}/issues/{number}/comments?per_page=100", paginate=True)
    if not isinstance(comments, list):
        return 2, "NOT CHECKED: the review comments cannot be re-read before the merge. Not a pass. Not merged."
    if review_fingerprint(comments) != seen_reviews:
        return 1, f"REFUSE: a rickbacci Argus review comment or Richard merges this. record changed or appeared after the APPROVE was checked for {head.lower()}. Not merged."
    return 0, ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--head", required=True)
    ap.add_argument("--repo", default=None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not HEAD_RE.match(a.head):
        print("REFUSE: --head must be the 40-character head sha. Not merged.")
        return 1
    repo = a.repo
    if not repo:
        code, out, err = gh(["repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"])
        if code != 0:
            print(f"NOT CHECKED: cannot tell the repository ({err}). Not merged.")
            return 2
        repo = out.strip()
    try:
        code, lines = decide(repo, a.pr, a.head)
    except (RuntimeError, json.JSONDecodeError) as e:
        print(f"NOT CHECKED: GitHub cannot be read ({e}). Not a pass. Not merged.")
        return 2
    for l in lines:
        print(l)
    if code != 0:
        print(f"RESULT: REFUSED. {repo}#{a.pr} not merged.")
        return 1
    try:
        code, line = recheck_before_merge(repo, a.pr, a.head, getattr(decide, "seen_reviews", None))
    except (RuntimeError, json.JSONDecodeError) as e:
        print(f"NOT CHECKED: GitHub cannot be re-read before the merge ({e}). Not a pass. Not merged.")
        return 2
    if code == 2:
        print(line)
        return 2
    if code != 0:
        print(line)
        print(f"RESULT: REFUSED. {repo}#{a.pr} not merged.")
        return 1
    if a.dry_run:
        print(f"RESULT: WOULD MERGE {repo}#{a.pr} at {a.head} (dry run; nothing merged).")
        return 0
    code, out, err = gh(["pr", "merge", str(a.pr), "--repo", repo, "--squash",
                         "--match-head-commit", a.head, "--author-email", AUTHOR_EMAIL])
    if code != 0:
        print(f"REFUSE: gh pr merge failed ({err}). Not merged.")
        return 1
    print(f"Merged {repo}#{a.pr} at {a.head} (squash).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
