#!/usr/bin/env python3
"""Squash-merge a pull request only when every CI check on its current head is green,
including the rule check, and the latest "Argus review:" comment is APPROVE and names that head.

Canonical copy: rickbacci/grokbot-sync tools/rule_check/merge_pr.py. Each other repo carries
this file as scripts/merge_pr.py. grokbot-sync itself keeps using checks/merge_pr.py.

Usage: python3 scripts/merge_pr.py --pr N --head <40-char sha> [--repo owner/name] [--dry-run]
--dry-run runs every check and prints the decision, but never merges.
Exit 0 merged (or would merge, with --dry-run), 1 refused, 2 not checked (never a pass).
Reads GitHub through the gh CLI. Standard library only.
"""
import argparse, json, re, subprocess, sys

HEAD_RE = re.compile(r"^[0-9a-fA-F]{40}$")
ARGUS_LINE = re.compile(r"^Argus review:\s*(.*?)\s*$")
HEAD_LINE = re.compile(r"^Head checked:\s*`?([0-9a-fA-F]{40})`?\s*$")
AUTHOR_EMAIL = "rickbacci@gmail.com"
OK_CONCLUSIONS = {"success", "neutral", "skipped"}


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


def verdicts(comments):
    """Argus verdict comments in time order: (verdict or None, named head or None, url)."""
    found = []
    for c in comments:
        lines = (c.get("body") or "").replace("\r", "").lstrip("\ufeff \t\n").splitlines()
        if not lines or not lines[0].startswith("Argus review:"):
            continue
        m = ARGUS_LINE.match(lines[0])
        v = m.group(1) if m and m.group(1) in ("APPROVE", "CHANGES") else None
        h = HEAD_LINE.match(lines[1].strip()).group(1).lower() if len(lines) > 1 and HEAD_LINE.match(lines[1].strip()) else None
        found.append((c.get("created_at", ""), c.get("id", 0), v, h, c.get("html_url", "")))
    found.sort(key=lambda x: (x[0], x[1]))
    return found


def checks_state(repo, sha):
    """(ok, detail). Every check run and commit status on sha must have passed; at least one must exist."""
    runs = []
    for page in api(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", paginate=True):
        runs += page.get("check_runs", []) if isinstance(page, dict) else []
    statuses = api(f"repos/{repo}/commits/{sha}/status").get("statuses", [])
    if not runs and not statuses:
        return False, "no CI checks found on the head"
    bad = [f"{r['name']} ({r.get('status')}/{r.get('conclusion')})" for r in runs
           if r.get("status") != "completed" or r.get("conclusion") not in OK_CONCLUSIONS]
    bad += [f"{s['context']} ({s.get('state')})" for s in statuses if s.get("state") != "success"]
    names = [r["name"] for r in runs] + [s["context"] for s in statuses]
    if bad:
        return False, "not green: " + ", ".join(bad)
    return True, f"{len(names)} check(s) green: " + ", ".join(names)


def decide(repo, number, head):
    """(exit, lines). exit 0 means the merge is allowed."""
    pr = api(f"repos/{repo}/pulls/{number}")
    current = ((pr.get("head") or {}).get("sha") or "").lower()
    if current != head.lower():
        return 1, [f"REFUSE: pull request {number} head is {current}, not {head}. Not merged."]
    if pr.get("state") != "open" or pr.get("merged"):
        return 1, [f"REFUSE: pull request {number} is not open. Not merged."]
    lines = []
    ok, detail = checks_state(repo, current)
    lines.append(("checks: " if ok else "REFUSE: checks ") + detail)
    vs = verdicts(api(f"repos/{repo}/issues/{number}/comments?per_page=100", paginate=True))
    if not vs:
        lines.append('REFUSE: no "Argus review:" comment on the pull request.')
        approved = False
    else:
        _, _, v, h, url = vs[-1]
        if v != "APPROVE":
            lines.append(f"REFUSE: the latest Argus verdict is {v or 'not in the right form'} ({url}).")
            approved = False
        elif h != current:
            lines.append(f"REFUSE: the latest APPROVE names {h or 'no head'}, not the current head {current} ({url}).")
            approved = False
        else:
            lines.append(f"Argus: APPROVE names the current head ({url}).")
            approved = True
    return (0 if ok and approved else 1), lines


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
