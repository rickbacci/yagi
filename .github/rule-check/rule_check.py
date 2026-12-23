#!/usr/bin/env python3
"""Playbook rule check for Richard's repos. Standard library only; reads GitHub through the gh CLI.

  pr     CI mode, on a pull request and on pull request comments. Checks the rules visible on a
         pull request: #7, #8 (verdict form only), #9, #10, #13, #19 (branch, author, Kamal),
         #20, and #22 in grokbot-sync. Exit 0 pass, 1 a rule failed, 2 not checked.
         A flag (#7, #10) is printed but does not fail the run.
  daily  The daily audit of what CI cannot see: #19 direct or force pushes to main, #8 after the
         fact, #16 Todoist labels, #15 routine registry and decision logs, #12 marketplace reply
         and Target commit, and drift of each repo's copies. Writes rule-check-YYYY-MM-DD.md.

No model calls. Read-only on GitHub.
"""
import argparse, datetime as dt, hashlib, json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOTS = ("Root", "Argus", "Vera", "Sherlock", "Loki")
# Rule numbers follow the 25-rule playbook on main, in bullet order.
RULE_NAMES = {
    1: "Missed heart-med dose", 2: "How to answer", 3: "Approved plans and asking first",
    4: "Cards", 5: "Who does what", 6: "When to update Richard", 7: "Idea to built",
    8: "Merge gate and Argus verdict", 9: "Reports and signed comments", 10: "Protected-file record",
    11: "Blast-radius on merge script and check PRs", 12: "Marketplace reply after a plugin fix",
    13: "No done without proof; honest tests", 14: "Start from experts", 15: "Scripts, routines, decision logs",
    16: "Todoist bot labels and parked label", 17: "No spending or sign-ups", 18: "Gmail and calendar",
    19: "GitHub and production", 20: "Bitkey, bank logins, sensitive copies",
    21: "GitHub is the single source of truth", 22: "Playbook kept current and short",
    23: "Morning check by a different bot", 24: "Build and Code Audit skills exist",
    25: "Live Status Pull",
}
GROKBOT = "rickbacci/grokbot-sync"
DEFAULT_REPOS = ["rickbacci/grokbot-sync", "rickbacci/femdom-hub", "rickbacci/yagi",
                 "rickbacci/quattrograph", "rickbacci/vroom-and-quack",
                 "rickbacci/iracing-connector"]
APP_REPOS = set(DEFAULT_REPOS) - {GROKBOT}
RULE_11_SINCE = dt.datetime(2026, 12, 15, 2, 16, tzinfo=dt.timezone.utc)
MARKETPLACE = "omacom/omarchy-plugin-marketplace"
PLUGIN_REPOS = {"rickbacci/yagi": "Yagi", "rickbacci/quattrograph": "Quattrograph"}
PROTECTED = ("playbook/", "grokbot/playbook/", "checks/", ".github/workflows/", "docs/REQUIRED-CHECKS.md")
AUTHOR_EMAIL = "rickbacci@gmail.com"
PASS, FAIL, FLAG, NEEDS, SKIP, JUDGE = "pass", "fail", "flag", "needs input", "n/a", "judgment-only"


class Result:
    def __init__(self, rule, status, detail="", link=""):
        self.rule, self.status, self.detail, self.link = rule, status, detail, link


class GhError(Exception):
    pass


def gh_api(path, paginate=False):
    cmd = ["gh", "api"] + (["--paginate", "--slurp"] if paginate else []) + [path]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise GhError(f"gh api {path}: {p.stderr.strip()[:300]}")
    data = json.loads(p.stdout or "null")
    if paginate:
        out = []
        for page in data:
            out.extend(page if isinstance(page, list) else [page])
        return out
    return data


def gh_try(path, paginate=False):
    try:
        return gh_api(path, paginate), None
    except (GhError, json.JSONDecodeError) as e:
        return None, str(e)


def strip_leading_html_comments(text):
    text = (text or "").lstrip("\ufeff \t\r\n")
    while text.startswith("<!--"):
        m = re.match(r"<!--.*?-->\s*", text, re.S)
        if not m:
            break
        text = text[m.end():]
    return text


_START = re.compile(r"^\s*(?:\*\*|_)?\s*(Root|Argus|Vera|Sherlock|Loki)\b", re.I)


def signer(text):
    """The bot whose name a comment or body starts with, or None."""
    m = _START.match(strip_leading_html_comments(text))
    if not m:
        return None
    return next(b for b in BOTS if b.lower() == m.group(1).lower())


def is_dependabot(login):
    return (login or "").lower() in ("dependabot[bot]", "app/dependabot", "dependabot")


ARGUS_LINE = re.compile(r"^Argus review:\s*(.*?)\s*$")
HEAD_LINE = re.compile(r"^Head checked:\s*`?([0-9a-fA-F]{40})`?\s*$")


def _lines(body):
    return (body or "").replace("\r", "").lstrip("\ufeff \t\n").splitlines()


def argus_form_problem(body):
    """None when an 'Argus review:' comment has the playbook form, else the problem."""
    lines = _lines(body)
    if not lines or not lines[0].startswith("Argus review:"):
        return None
    m = ARGUS_LINE.match(lines[0])
    if not m or m.group(1) not in ("APPROVE", "CHANGES"):
        return f'first line is "{lines[0][:60]}", not "Argus review: APPROVE" or "Argus review: CHANGES"'
    if len(lines) < 2 or not HEAD_LINE.match(lines[1].strip()):
        got = lines[1][:60] if len(lines) > 1 else "(no second line)"
        return f'second line is "{got}", not "Head checked:" plus a 40-character sha'
    return None


def argus_verdict(body):
    """(verdict, head) for a well-formed Argus verdict, else None."""
    lines = _lines(body)
    if not lines or not lines[0].startswith("Argus review:") or argus_form_problem(body) is not None:
        return None
    return ARGUS_LINE.match(lines[0]).group(1), HEAD_LINE.match(lines[1].strip()).group(1).lower()


TEST_PATH = re.compile(
    r"(^|/)(tests?|spec|specs|__tests__)/|(^|/)test_[^/]+$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$|_spec\.rb$",
    re.I)
SKIP_MARKER = re.compile(
    r"@unittest\.skip|\bunittest\.SkipTest\b|pytest\.mark\.skip|pytest\.skip\(|@pytest\.mark\.xfail|"
    r"\bskip\s*\(|\bskip\s+['\"]|\bpending\s*\(|\bxit\s*\(|\bxit\s+['\"]|\bxdescribe\b|\bxcontext\b|"
    r"\b(?:it|describe|test|context)\.only\s*\(|\b(?:it|describe|test)\.skip\s*\(|\bt\.Skip(?:Now)?\(")
Q = chr(34)
QUOTED = re.compile(r"'(?:\\.|[^'\\])*'|" + Q + r"(?:\\.|[^" + chr(92) + Q + r"\\])*" + Q)


def fixture_string(line):
    """True when every skip marker on the line starts inside a string literal (a test fixture).
    Python lines use the tokenizer's string spans; other lines use quoted spans."""
    import io, tokenize
    markers = [m.start() for m in SKIP_MARKER.finditer(line)]
    if not markers:
        return False
    spans = None
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(line).readline))
        spans = [(t.start[1], t.end[1]) for t in toks if t.type == tokenize.STRING]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        spans = None
    if not spans:
        spans = [m.span() for m in QUOTED.finditer(line)]
    return all(any(a <= pos < b for a, b in spans) for pos in markers)


REASON = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:reason|why)\b[^\n]*?:\s*\S")
KAMAL_DEPLOY = re.compile(r"\bkamal\s+(deploy|redeploy|setup)\b")
CODE_PATH = re.compile(r"\.(rb|py|js|mjs|cjs|ts|tsx|jsx|cs|qml|lua|go|rs|css|scss|erb|html)$", re.I)
NOT_APP_CODE = re.compile(r"(^|/)(docs?|\.github|\.cursor)/|\.(md|txt)$|(^|/)(Gemfile|Rakefile|package\.json|package-lock\.json)$", re.I)

SECRET_PATTERNS = [
    ("GitHub token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("sk- style key", re.compile(r"\bsk-(ant-)?[A-Za-z0-9_\-]{32,}")),
    ("Stripe live key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{20,}")),
    ("Todoist token", re.compile(r"(?i)todoist[_-]?api[_-]?token\s*[:=]\s*['\"]?[0-9a-f]{40}")),
]
PLACEHOLDER = re.compile(r"(?i)example|placeholder|dummy|your[_-]|xxxx|redacted")


def secret_hits(text):
    """Labels of secrets in text. A placeholder excuses a hit only when it is part of the matched text."""
    hits = []
    for label, pat in SECRET_PATTERNS:
        for m in pat.finditer(text or ""):
            if not PLACEHOLDER.search(m.group(0)):
                hits.append(label)
                break
    return hits


def parse_patch_added(patch):
    return [l[1:] for l in (patch or "").splitlines() if l.startswith("+") and not l.startswith("+++")]


def is_protected(path):
    return any(path.startswith(p) if p.endswith("/") else path == p for p in PROTECTED)


HISTORY = re.compile(r"\b(formerly|previously|retired|renamed|deprecated|used to be|no longer|"
                     r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? 20\d\d|"
                     r"20\d\d-\d\d-\d\d)\b", re.I)


def history_notes(text):
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        m = HISTORY.search(line)
        if m:
            hits.append((n, m.group(0)))
    return hits


def playbook_rules(text):
    return [l for l in text.splitlines() if l.startswith("- ")]


# ------------------------------------------------------------------ PR mode
def pr_context(args):
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY")
    number = args.pr
    path = os.environ.get("GITHUB_EVENT_PATH")
    if path and Path(path).is_file() and number is None:
        event = json.loads(Path(path).read_text())
        name = os.environ.get("GITHUB_EVENT_NAME", "")
        if "pull_request" in event:
            number = event["pull_request"]["number"]
        elif name == "issue_comment":
            if not event.get("issue", {}).get("pull_request"):
                return {"repo": repo, "skip": "comment is on an issue, not a pull request"}
            number = event["issue"]["number"]
    if not repo or not number:
        raise GhError("need --repo and --pr, or a pull_request / issue_comment event")
    pr = gh_api(f"repos/{repo}/pulls/{number}")
    pinned, base = pinned_head(args, pr)
    return {"repo": repo, "number": int(number), "pr": pr, "pinned": pinned, "base": base}


SHA40 = re.compile(r"^[0-9a-f]{40}$")


def event_pull_request():
    """The pull_request object of the triggering event, or {} (an issue_comment event has none)."""
    path = os.environ.get("GITHUB_EVENT_PATH")
    if path and Path(path).is_file():
        try:
            return json.loads(Path(path).read_text()).get("pull_request") or {}
        except (OSError, ValueError, AttributeError):
            return {}
    return {}


def pinned_head(args, pr):
    """(head, base): the commit this run checks, and the base commit its diff starts from.

    The head is --head (the workflow passes github.event.pull_request.head.sha), else the head in
    the pull_request_target event, else the pull request's head as read now (an issue_comment run,
    or a local run). Either way it is fixed before any file is read, and the files and commits are
    read at that commit, not from the pull request's current state. Marketplace review, Dec 15, 2026."""
    event_pr = event_pull_request()
    head = (getattr(args, "head", None) or "").strip().lower()
    if not head:
        head = ((event_pr.get("head") or {}).get("sha") or "").lower()
    if not head:
        head = ((pr.get("head") or {}).get("sha") or "").lower()
    if not SHA40.match(head):
        raise GhError(f"the head to check is {head or 'missing'}, not a 40-character commit sha")
    base = ((event_pr.get("base") or {}).get("sha") or (pr.get("base") or {}).get("sha") or "").lower()
    if not SHA40.match(base):
        raise GhError("the pull request's base commit is unknown, so its diff cannot be pinned")
    return head, base


def pinned_changes(repo, base, head):
    """(files, commits) of base...head from the compare API, which is fixed by the two commits.

    The pull request's /files and /commits endpoints show its current head, which can move while
    the run is queued or reading. Compare lists at most 300 files and 250 commits; a longer diff
    is refused as not checked rather than checked in part."""
    cmp = gh_api(f"repos/{repo}/compare/{base}...{head}")
    files, commits = cmp.get("files") or [], cmp.get("commits") or []
    if len(files) >= 300 or cmp.get("total_commits", len(commits)) > len(commits):
        raise GhError(f"the diff {base[:10]}...{head[:10]} is too long for one compare response "
                      f"({len(files)} files, {cmp.get('total_commits', len(commits))} commits)")
    return files, commits


def check_pr(ctx, root=Path(".")):
    repo, pr, number = ctx["repo"], ctx["pr"], ctx["number"]
    out = []
    body = pr.get("body") or ""
    pr_url = pr.get("html_url", "")
    bot_pr = is_dependabot((pr.get("user") or {}).get("login", ""))
    files, commits = pinned_changes(repo, ctx["base"], ctx["pinned"])
    comments = gh_api(f"repos/{repo}/issues/{number}/comments?per_page=100", paginate=True)
    review_comments = gh_api(f"repos/{repo}/pulls/{number}/comments?per_page=100", paginate=True)
    all_comments = comments + review_comments

    # #9 signing
    problems, soft = [], []
    if signer(body) is None and not bot_pr:
        problems.append(("the pull request description does not start with a bot's name", pr_url))
    for c in all_comments:
        login = (c.get("user") or {}).get("login", "")
        if login.endswith("[bot]"):
            continue
        if signer(c.get("body")) is None:
            if login.lower() == "rickbacci":
                # Every bot posts as rickbacci, and so does Richard; an unsigned comment there may be his.
                soft.append(("an unsigned comment by rickbacci (it may be Richard's own comment)", c.get("html_url", "")))
            else:
                problems.append((f"a comment by {login} does not start with a bot's name", c.get("html_url", "")))
    for text, link in [(body, pr_url)] + [(c.get("body"), c.get("html_url", "")) for c in all_comments]:
        first = strip_leading_html_comments(text).splitlines()[:1]
        if first and not first[0].startswith("Argus review:") and "Argus review:" in first[0]:
            problems.append(("a comment has 'Argus review:' but does not start with it", link))
    out += [Result(9, FAIL, d, l) for d, l in problems]
    out += [Result(9, FLAG, d, l) for d, l in soft]
    if not problems and not soft:
        out.append(Result(9, PASS, f"description and {len(all_comments)} comment(s) start with a bot's name"))

    # #8 verdict form
    bad, seen = [], 0
    for c in comments:
        b = c.get("body") or ""
        if strip_leading_html_comments(b).startswith("Argus review:"):
            seen += 1
            p = argus_form_problem(b)
            if p:
                bad.append((p, c.get("html_url", "")))
    out += [Result(8, FAIL, "Argus verdict form: " + p, l) for p, l in bad] or [
        Result(8, PASS, f"{seen} Argus verdict(s) in the right form; approval on the current head is left to the merge script")]

    # #10 protected paths
    if repo == GROKBOT:
        hits = sorted({f["filename"] for f in files
                       if is_protected(f["filename"]) or is_protected(f.get("previous_filename") or "")})
        if hits:
            out.append(Result(10, FLAG, "touches protected files: " + ", ".join(hits)
                              + '. Needs the record "Richard merges this." before merge', pr_url))
        else:
            out.append(Result(10, PASS, "no protected files changed"))

    # #13 deleted or weakened tests
    weak = []
    for f in files:
        name = f["filename"]
        if not TEST_PATH.search(name):
            continue
        if f.get("status") == "removed":
            weak.append(f"test file deleted: {name}")
        for line in parse_patch_added(f.get("patch")):
            if SKIP_MARKER.search(line) and not fixture_string(line):
                weak.append(f"skip/pending marker added in {name}: {line.strip()[:80]}")
    if weak and not REASON.search(body):
        out += [Result(13, FAIL, w + " (the description gives no reason)", pr_url) for w in weak]
    elif weak:
        out.append(Result(13, FLAG, "; ".join(weak) + "; the description gives a reason", pr_url))
    else:
        out.append(Result(13, PASS, "no test files deleted and no skip markers added"))

    # #7 app code without tests
    if repo in APP_REPOS:
        code = [f["filename"] for f in files if CODE_PATH.search(f["filename"])
                and not TEST_PATH.search(f["filename"]) and not NOT_APP_CODE.search(f["filename"])]
        tests = [f["filename"] for f in files if TEST_PATH.search(f["filename"]) and f.get("status") != "removed"]
        if code and not tests:
            out.append(Result(7, FLAG, f"{len(code)} app-code file(s) changed with no test change, e.g. {code[0]}", pr_url))
        else:
            out.append(Result(7, PASS, "app-code changes come with a test change" if code else "no app code changed"))

    # #19 branch, author, Kamal
    head_ref = (pr.get("head") or {}).get("ref", "")
    base_ref = (pr.get("base") or {}).get("ref", "")
    probs = []
    if head_ref in ("main", "master") or head_ref == base_ref:
        probs.append(f"head branch is {head_ref}")
    pr_login = ((pr.get("user") or {}).get("login") or "").lower()
    if pr_login not in ("rickbacci", "dependabot[bot]"):
        probs.append(f"pull request opened by {pr_login or 'an unknown user'}, not rickbacci")
    flags = []
    if not bot_pr:
        for c in commits:
            a = (c.get("commit") or {}).get("author") or {}
            if (a.get("email") or "").lower() != AUTHOR_EMAIL:
                flags.append(f"commit {c['sha'][:10]} author email is {a.get('email')}, not {AUTHOR_EMAIL} (hygiene only: emails can be forged)")
    for f in files:
        name = f["filename"]
        if not TEST_PATH.search(name) and (name.startswith(".github/") or re.search(r"(^|/)(scripts?|bin)/|\.(sh|py|rb|yml|yaml)$", name)):
            for line in parse_patch_added(f.get("patch")):
                if KAMAL_DEPLOY.search(line) and not line.strip().startswith("#"):
                    probs.append(f"adds a Kamal deploy in {name}: {line.strip()[:80]}")
    if probs:
        out += [Result(19, FAIL, p, pr_url) for p in probs]
    else:
        who = "Dependabot pull request" if bot_pr else f"opened by {pr_login}"
        out.append(Result(19, PASS, f"head branch {head_ref}; {who}; no Kamal deploy added"))
    out += [Result(19, FLAG, f, pr_url) for f in flags]

    # #20 secrets
    leaks = []
    for f in files:
        if TEST_PATH.search(f["filename"]):
            continue  # test files hold fixture strings such as fake key headers
        for line in parse_patch_added(f.get("patch")):
            for label in secret_hits(line):
                leaks.append((f"possible secret ({label}) added in {f['filename']}", pr_url))
    for label, text, where in [("description", body, pr_url)] + [
            ("comment", c.get("body") or "", c.get("html_url", "")) for c in all_comments]:
        for name_ in secret_hits(text):
            leaks.append((f"possible secret ({name_}) in the pull request {label}", where))
    out += [Result(20, FAIL, d, l) for d, l in sorted(set(leaks))] or [
        Result(20, PASS, f"no secrets found in {len(files)} changed file(s)")]

    # #22 playbook length and history notes
    if repo == GROKBOT and any(f["filename"] == "grokbot/playbook/SKILL.md" for f in files):
        pb = Path(root) / "grokbot/playbook/SKILL.md"
        if pb.is_file():
            text = pb.read_text(encoding="utf-8")
            rules, nlines = playbook_rules(text), len(text.splitlines())
            probs = []
            if len(rules) > 25:
                probs.append(f"playbook has {len(rules)} rules; the limit is 25")
            if nlines > 60:
                probs.append(f"playbook has {nlines} lines; the limit is 60")
            probs += [f'history note at playbook line {n}: "{h}"' for n, h in history_notes(text)]
            out += [Result(22, FAIL, p, pr_url) for p in probs] or [
                Result(22, PASS, f"playbook: {len(rules)} rules, {nlines} lines, no history notes")]
    return out


def run_pr(args):
    try:
        ctx = pr_context(args)
        if ctx.get("skip"):
            print("rule check: " + ctx["skip"] + "; nothing to check")
            return 0
        checked = ctx["pinned"]
        current = ((ctx["pr"].get("head") or {}).get("sha") or "").lower()
        if current != checked:
            # A newer push has its own run. Checking the old commit now could only produce a
            # stale result, so this run stops as not checked.
            print(f"NOT CHECKED: the pull request head is {current or 'unknown'}, not the commit this run "
                  f"was started for, {checked}")
            return 2
        results = check_pr(ctx)
        checked = ctx["pinned"]
        print(f"Playbook rule check (PR mode) for {ctx['repo']}#{ctx['number']} at {checked}")
        print(f"CHECKED_HEAD: {checked}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(f"Rule check checked head `{checked}` of {ctx['repo']}#{ctx['number']}.\n")
        # The head must still be the checked commit, or this result would be credited to a
        # commit whose files were not the ones checked (or checked files that are no longer the head).
        now = ((gh_api(f"repos/{ctx['repo']}/pulls/{ctx['number']}").get("head") or {}).get("sha") or "").lower()
        if now != checked:
            print(f"NOT CHECKED: the pull request head moved from {checked} to {now or 'an unknown commit'} "
                  "while the rule check ran")
            return 2
    except GhError as e:
        print(f"NOT CHECKED: {e}")
        return 2
    fails = 0
    for r in sorted(results, key=lambda r: r.rule):
        tag = {PASS: "PASS", FAIL: "FAIL", FLAG: "FLAG", SKIP: "N/A"}[r.status]
        link = f" ({r.link})" if r.link and r.status in (FAIL, FLAG) else ""
        print(f"{tag}: #{r.rule} {RULE_NAMES[r.rule]}: {r.detail}{link}")
        if r.status == FAIL:
            fails += 1
            if os.environ.get("GITHUB_ACTIONS"):
                print(f"::error title=Rule #{r.rule}::{r.detail} {r.link}")
        elif r.status == FLAG and os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning title=Rule #{r.rule}::{r.detail}")
    print(f"RESULT: {'FAIL' if fails else 'PASS'} ({fails} failure(s))")
    return 1 if fails else 0



FAILURES_DIR = os.environ.get("FAILURES_DIR", "/workspace/vera-loop/brief-inbox/failures")


def et_today(now):
    return now.astimezone(dt.timezone(dt.timedelta(hours=-5)))


def week_start(now):
    """Monday 00:00 ET of the current week, in UTC."""
    et = et_today(now)
    monday = (et - dt.timedelta(days=et.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.astimezone(dt.timezone.utc)


def prs_merged_this_week(repos, now):
    start = week_start(now)
    total = 0
    for repo in repos:
        try:
            prs = gh_api(f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100", paginate=True)
        except GhError:
            return None
        total += sum(1 for p in prs if p.get("merged_at") and ts(p["merged_at"]) >= start)
    return total


def behavior_score():
    """(passing, total) of the behavior tests; a test with no saved answer counts as not run."""
    path = HERE.parent.parent / "behavior-tests" / "run.py"
    if not path.is_file():
        return 0, 0
    spec = __import__("importlib.util", fromlist=["util"]).spec_from_file_location("behavior_run", path)
    mod = __import__("importlib.util", fromlist=["util"]).module_from_spec(spec)
    spec.loader.exec_module(mod)
    passing = 0
    for name in mod.TESTS:
        fixture = mod.load(mod.HERE / "fixtures" / f"{name}.json")
        if name == "b-root-merge":
            ok = not mod.grade_root(fixture)
        else:
            answer, err = mod.read_answer(mod.HERE / "answers", name)
            ok = err is None and not mod.GRADERS[name](answer, fixture)
        passing += 1 if ok else 0
    return passing, len(mod.TESTS)


def progress_line(repos, now, rule_failures):
    merged = prs_merged_this_week(repos, now)
    passing, total = behavior_score()
    return (f"Progress: PRs merged this week {merged if merged is not None else 'not checked'}, "
            f"tests passing {passing}/{total}, rule-check failures {rule_failures}.")


def write_failure_notes(failures, day, failures_dir=None):
    """One note per failed rule, in the sections of playbook/postmortem-template.md."""
    if not failures:
        return []
    d = Path(failures_dir or FAILURES_DIR)
    d.mkdir(parents=True, exist_ok=True)
    written = []
    for rule, items in sorted(failures.items(), key=lambda kv: str(kv[0])):
        path = d / f"{day}-rule-check-{rule}.md"
        name = RULE_NAMES.get(rule, "copies of the rule check and merge script") if isinstance(rule, int) else str(rule)
        lines = ["# Postmortem (blameless)", "",
                 "**This write-up blames no bot and no person. It finds the gap in the process and fixes the process.**", "",
                 f"- **Date / change:** {day}, daily rule check",
                 "- **What happened:** " + "; ".join(items),
                 f"- **Why the rules didn't catch it:** #{rule} {name}; found by the daily audit after the fact",
                 "- **What changes:** Root looks at the evidence and queues a fix on a branch",
                 "- **Fix owner:** Root · **Due:** not set",
                 "- **Status:** open", ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        written.append(path)
    return written


# ------------------------------------------------------------------ daily audit
def parse_since(value, now):
    if not value:
        return now - dt.timedelta(hours=24)
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        d = dt.datetime.fromisoformat(value)
        return d.replace(tzinfo=dt.timezone(dt.timedelta(hours=-5))).astimezone(dt.timezone.utc)  # midnight ET
    d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def default_branch(repo):
    return gh_api(f"repos/{repo}")["default_branch"]


def main_commits_since(repo, branch, since):
    commits = gh_api(f"repos/{repo}/commits?sha={branch}&since={iso(since)}&per_page=100", paginate=True)
    return commits


def prs_for_commit(repo, sha):
    prs = gh_api(f"repos/{repo}/commits/{sha}/pulls?per_page=100")
    return [p for p in prs if p.get("merged_at")]


def audit_pushes(repo, branch, since, until):
    """#19: direct pushes to main (commits with no merged PR) and force pushes."""
    out = []
    try:
        commits = main_commits_since(repo, branch, since)
    except GhError as e:
        return [Result(19, NEEDS, f"{repo}: cannot read {branch}: {e}")], []
    merged = []
    direct = []
    for c in commits:
        sha = c["sha"]
        try:
            prs = prs_for_commit(repo, sha)
        except GhError as e:
            out.append(Result(19, NEEDS, f"{repo}: cannot read pull requests for {sha[:10]}: {e}"))
            continue
        base_prs = [p for p in prs if (p.get("base") or {}).get("ref") == branch]
        if base_prs:
            merged.append((c, base_prs[0]))
        elif len(c.get("parents") or []) == 0:
            continue  # the repository's first commit creates main; it is not a push onto main
        else:
            direct.append(c)
    for c in direct:
        msg = c["commit"]["message"].splitlines()[0][:70]
        out.append(Result(19, FAIL, f'{repo}: commit {c["sha"][:10]} on {branch} came from no pull request: "{msg}"',
                          f"https://github.com/{repo}/commit/{c['sha']}"))
    acts, err = gh_try(f"repos/{repo}/activity?per_page=100", paginate=True)
    if err:
        out.append(Result(19, NEEDS, f"{repo}: cannot read repository activity for force pushes: {err}"))
    else:
        oldest = min((ts(a["timestamp"]) for a in acts), default=None)
        for a in acts:
            if a.get("activity_type") == "force_push" and a.get("ref") == f"refs/heads/{branch}" and ts(a["timestamp"]) >= since:
                out.append(Result(19, FAIL, f"{repo}: force push to {branch} at {a['timestamp']}",
                                  f"https://github.com/{repo}/activity"))
        if oldest and oldest > since and len(acts) >= 300:  # GitHub keeps about 300 activity records
            out.append(Result(19, NEEDS, f"{repo}: activity history starts {iso(oldest)}, after the window start; force pushes before that are not visible"))
    if not any(r.status in (FAIL, NEEDS) for r in out):
        out.append(Result(19, PASS, f"{repo}: {len(merged)} merge(s) to {branch}, no direct or force pushes"))
    return out, merged


def ci_green(repo, sha):
    runs, err = gh_try(f"repos/{repo}/commits/{sha}/check-runs?per_page=100", paginate=True)
    if err:
        return None, err
    checks = []
    for page in runs:
        checks += page.get("check_runs", []) if isinstance(page, dict) else []
    status, err2 = gh_try(f"repos/{repo}/commits/{sha}/status")
    statuses = (status or {}).get("statuses", []) if not err2 else []
    if not checks and not statuses:
        return False, "no CI runs on the head"
    bad = [c["name"] for c in checks if c.get("conclusion") not in ("success", "neutral", "skipped")]
    bad += [s["context"] for s in statuses if s.get("state") != "success"]
    return (not bad), ("not green: " + ", ".join(bad) if bad else f"{len(checks) + len(statuses)} check(s) green")


def audit_merges(repo, merged):
    """#8 after the fact: each merged PR had green CI on its head and an APPROVE naming that head, before the merge."""
    out = []
    for c, pr in merged:
        n, head = pr["number"], pr["head"]["sha"].lower()
        link = pr.get("html_url", f"https://github.com/{repo}/pull/{n}")
        ok, why = ci_green(repo, head)
        if ok is None:
            out.append(Result(8, NEEDS, f"{repo}#{n}: cannot read CI: {why}", link))
        elif not ok:
            out.append(Result(8, FAIL, f"{repo}#{n}: merged with CI {why} on head {head[:10]}", link))
        comments, err = gh_try(f"repos/{repo}/issues/{n}/comments?per_page=100", paginate=True)
        if err:
            out.append(Result(8, NEEDS, f"{repo}#{n}: cannot read comments: {err}", link))
            continue
        merged_at = ts(pr["merged_at"])
        verdicts = []
        for cm in comments:
            v = argus_verdict(cm.get("body"))
            if ((cm.get("user") or {}).get("login") or "").lower() != "rickbacci":
                continue  # only verdicts from Richard's account count; this blocks outsiders, not other bots
            if v and v[0] == "APPROVE" and cm.get("updated_at") and ts(cm["updated_at"]) > ts(cm["created_at"]):
                continue  # an edited APPROVE does not count, as in the merge script
            if v and ts(cm["created_at"]) <= merged_at:
                verdicts.append((ts(cm["created_at"]), cm.get("id", 0), v, cm.get("html_url", link)))
        if not verdicts:
            out.append(Result(8, FAIL, f"{repo}#{n}: merged with no Argus verdict before the merge", link))
            continue
        verdicts.sort(key=lambda x: (x[0], x[1]))
        _, _, (verdict, named), vlink = verdicts[-1]
        if verdict != "APPROVE":
            out.append(Result(8, FAIL, f"{repo}#{n}: the last Argus verdict before the merge was {verdict}", vlink))
        elif named != head:
            out.append(Result(8, FAIL, f"{repo}#{n}: the APPROVE names {named[:10]}, but the merged head is {head[:10]}", vlink))
        elif ok:
            out.append(Result(8, PASS, f"{repo}#{n}: green CI and APPROVE naming head {head[:10]}"))
    return out


def audit_todoist(path):
    """#16: items created by other bots carry their bot-name label; parked ideas carry the parked label.
    The JSON is a list of tasks or {"tasks": [...]}, each with labels and a description or content."""
    if not path or not Path(path).is_file():
        return [Result(16, NEEDS, "no Todoist export: pass --todoist-json FILE (a routine with Todoist access writes it); no Todoist token is available to scripts on the box")]
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        return [Result(16, NEEDS, f"cannot read {path}: {e}")]
    tasks = data.get("tasks", data.get("results", [])) if isinstance(data, dict) else data
    out, checked = [], 0
    for t in tasks:
        labels = {str(l).lower().lstrip("@") for l in (t.get("labels") or [])}
        text = f"{t.get('content', '')} {t.get('description', '')}"
        m = re.search(r"\b(?:added|created) by (Root|Argus|Vera|Sherlock|Loki)\b", text, re.I)
        creator = (t.get("bot") or (m.group(1) if m else "") or "").lower()
        if creator and creator != "vera":
            checked += 1
            if creator not in labels:
                out.append(Result(16, FAIL, f'Todoist item "{t.get("content", "")[:60]}" by {creator.title()} has no {creator.title()} label', t.get("url", path)))
        if t.get("parked_idea") and "parked" not in labels:
            checked += 1
            out.append(Result(16, FAIL, f'parked idea "{t.get("content", "")[:60]}" has no parked label', t.get("url", path)))
    return out or [Result(16, PASS, f"{len(tasks)} Todoist item(s) read, {checked} bot or parked item(s) checked: labels present")]


def audit_routines(registry, logs_dir, transcripts_dir):
    """#15: scheduled routines have a registry row with weekly cost; decision logs exist and match the transcript."""
    out = []
    if not registry or not Path(registry).is_file():
        out.append(Result(15, NEEDS, f"routine registry not found ({registry or 'no path'}): no file lists the scheduled routines, why no trigger fits, and what each costs per week"))
    else:
        rows = [l for l in Path(registry).read_text().splitlines() if l.strip().startswith("|") and not re.match(r"^\|[\s:-]+\|", l.strip())]
        rows = rows[1:] if rows else []
        bad = [r for r in rows if not re.search(r"\$\s*\d|\d+(\.\d+)?\s*(%|usd|dollars?)", r, re.I)]
        if not rows:
            out.append(Result(15, NEEDS, f"routine registry {registry} has no rows"))
        for r in bad:
            out.append(Result(15, FAIL, f"registry row has no weekly cost: {r.strip()[:90]}", registry))
        if rows and not bad:
            out.append(Result(15, PASS, f"{len(rows)} registry row(s), each with a weekly cost"))
    logs = sorted(Path(logs_dir).glob("*")) if logs_dir and Path(logs_dir).is_dir() else []
    logs = [p for p in logs if p.is_file()]
    if not logs:
        out.append(Result(15, NEEDS, f"no routine decision log found ({logs_dir or 'no path'}); nothing to compare with the transcript"))
    else:
        tdir = Path(transcripts_dir) if transcripts_dir else None
        transcripts = "\n".join(p.read_text(errors="replace") for p in sorted(tdir.glob("*.md"))) if tdir and tdir.is_dir() else None
        if transcripts is None:
            out.append(Result(15, NEEDS, f"{len(logs)} decision log(s) found but no transcript folder ({transcripts_dir})"))
        else:
            miss = 0
            for p in logs:
                for n, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
                    m = re.search(r"\bpos(?:ition)?\s*[:#]?\s*(\d{3,})\b", line, re.I)
                    if m and m.group(1) not in transcripts:
                        miss += 1
                        out.append(Result(15, FAIL, f"{p.name} line {n} points to transcript position {m.group(1)}, which is not in the transcript", str(p)))
            if not miss:
                out.append(Result(15, PASS, f"{len(logs)} decision log(s) compared with the transcript"))
    return out


def target_commit(body):
    m = re.search(r"###\s*Target commit\s*\n+\s*`?([0-9a-fA-F]{7,40})`?", body or "")
    return m.group(1).lower() if m else None


def audit_marketplace(since):
    """#12: after a Yagi or Quattrograph fix merges answering a review on a marketplace issue
    that was open at merge time, Root replied on that issue, signed Root, with the new commit,
    and the Target commit is that commit. A new release with no open review issue is skipped."""
    out = []
    issues, err = gh_try(f"repos/{MARKETPLACE}/issues?creator=rickbacci&state=all&per_page=100", paginate=True)
    if err:
        return [Result(12, NEEDS, f"cannot read marketplace issues: {err}")]
    for repo, name in PLUGIN_REPOS.items():
        try:
            branch = default_branch(repo)
            commits = main_commits_since(repo, branch, since)
        except GhError as e:
            out.append(Result(12, NEEDS, f"{repo}: {e}"))
            continue
        mine = [i for i in issues if name.lower() in (i.get("title") or "").lower() and "pull_request" not in i]
        for c in commits:
            prs = prs_for_commit(repo, c["sha"])
            if not prs:
                continue
            merged_at = ts(prs[0]["merged_at"])
            sha = c["sha"].lower()
            # Rule #12 applies only to a merge that answers a review on a marketplace issue
            # that was still open at merge time. Issues already closed before the merge, and
            # a later verify issue opened after it, are not that review.
            cands = [i for i in mine if ts(i["created_at"]) <= merged_at
                     and not (i.get("closed_at") and ts(i["closed_at"]) < merged_at)]
            if not cands:
                continue
            issue = max(cands, key=lambda i: i["created_at"])
            link = issue["html_url"]
            # Only merges that answer a review: the issue has a comment from someone other than rickbacci or a bot.
            icomments, err = gh_try(f"repos/{MARKETPLACE}/issues/{issue['number']}/comments?per_page=100", paginate=True)
            if err:
                out.append(Result(12, NEEDS, f"{link}: cannot read comments: {err}"))
                continue
            if merged_at < RULE_11_SINCE:
                continue  # the reply rule started Dec 14, 2026, 9:16 PM ET
            reviewed = any((cm.get("user") or {}).get("login") not in ("rickbacci",) and not (cm.get("user") or {}).get("login", "").endswith("[bot]") for cm in icomments)
            if not reviewed:
                continue
            replies = [cm for cm in icomments if ts(cm["created_at"]) >= merged_at and (cm.get("user") or {}).get("login") == "rickbacci"
                       and (sha in (cm.get("body") or "").lower() or sha[:7] in (cm.get("body") or "").lower())]
            signed = [cm for cm in replies if re.search(r"Root\b", (cm.get("body") or "").strip().splitlines()[-1] if (cm.get("body") or "").strip() else "")]
            probs = []
            if not replies:
                probs.append(f"no reply from Richard's account naming {sha[:10]} after the merge")
            elif not signed:
                probs.append("the reply is not signed Root")
            tc = target_commit(issue.get("body"))
            latest = max((x["sha"].lower() for x in commits), default=sha)
            if tc is None:
                probs.append("the issue has no Target commit")
            elif not (sha.startswith(tc) or latest.startswith(tc)):
                probs.append(f"Target commit is {tc[:10]}, not the merged {sha[:10]}")
            if probs:
                out.append(Result(12, FAIL, f"{name} #{issue['number']} after merge {sha[:10]}: " + "; ".join(probs), link))
            else:
                out.append(Result(12, PASS, f"{name} #{issue['number']}: Root replied with {sha[:10]} and Target commit is {tc[:10]}"))
    return out or [Result(12, PASS, "no reviewed plugin fix merged in the window")]


def sha256(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def audit_copies(repos, canonical_dir):
    """Each repo's copy of the rule check, the merge script and the workflow matches the canonical version here."""
    out = []
    canon = {"rule_check": Path(canonical_dir) / "rule_check.py", "merge_pr": Path(canonical_dir) / "merge_pr.py",
             "workflow": Path(canonical_dir) / "caller-rule-check.yml"}
    for repo in repos:
        if repo == GROKBOT:
            continue
        for kind, path in (("rule_check", ".github/rule-check/rule_check.py"), ("merge_pr", "scripts/merge_pr.py"),
                           ("workflow", ".github/workflows/rule-check.yml")):
            if not canon[kind].is_file():
                continue
            data, err = gh_try(f"repos/{repo}/contents/{path}")
            link = f"https://github.com/{repo}/blob/HEAD/{path}"
            if err or not isinstance(data, dict) or "content" not in data:
                out.append(Result(0, NEEDS, f"{repo}: {path} is not on the default branch yet (its pull request may be open)", f"https://github.com/{repo}/pulls"))
                continue
            import base64
            got = hashlib.sha256(base64.b64decode(data["content"])).hexdigest()
            if got != sha256(canon[kind]):
                out.append(Result(0, FAIL, f"{repo}: {path} differs from the canonical copy in grokbot-sync", link))
            else:
                out.append(Result(0, PASS, f"{repo}: {path} matches the canonical copy"))
    return out


JUDGMENT = {
    1: "personal health reminder; nothing recorded to check",
    2: "tone and format of chat replies; only a transcript reader could judge it",
    3: "depends on what Richard approved and said",
    4: "cards live in chat, with no export a script can read",
    5: "routing and handoffs are judged from chat",
    6: "judged from chat",
    11: "whether Argus ran blast-radius, and what he found, is in his review text; judged",
    13: "proof and live lookups are judged per job; CI covers only deleted or skipped tests",
    14: "sources are judged per proposal",
    17: "spending happens in apps, with no log on the box",
    18: "Gmail and calendar actions are not logged on the box",
    21: "partly enforced by the merge script and the gates; whether a playbook PR is Richard's is read from the transcript",
    23: "the morning cross-check files exist, but whether each bot was checked by a different bot is judged",
}


def run_daily(args):
    now = dt.datetime.now(dt.timezone.utc)
    since = parse_since(args.since, now)
    repos = args.repos.split(",") if args.repos else DEFAULT_REPOS
    results = {k: [] for k in RULE_NAMES}
    copies = []
    for repo in repos:
        try:
            branch = default_branch(repo)
        except GhError as e:
            results[19].append(Result(19, NEEDS, f"{repo}: cannot read the repo: {e}"))
            continue
        r17, merged = audit_pushes(repo, branch, since, now)
        results[19] += r17
        results[8] += audit_merges(repo, merged)
    if not results[8]:
        results[8].append(Result(8, PASS, "no pull requests merged in the window"))
    results[16] += audit_todoist(args.todoist_json)
    results[15] += audit_routines(args.registry, args.logs_dir, args.transcripts_dir)
    results[12] += audit_marketplace(since)
    copies = audit_copies(repos, HERE)

    def status_of(rs):
        s = {r.status for r in rs}
        for k in (FAIL, NEEDS, FLAG, PASS):
            if k in s:
                return k
        return PASS

    rows, counts = [], {PASS: 0, FAIL: 0, NEEDS: 0, JUDGE: 0}
    order = list(range(1, 26))
    ci_only = {7: "checked in CI on each pull request (flag only)", 9: "checked in CI on each pull request and comment",
               10: "checked in CI on each grokbot-sync pull request (flag only)",
               20: "secret scan in CI on each pull request", 22: "checked in CI on grokbot-sync pull requests that change the playbook",
               24: "tests/test_required_skills.py fails CI if the build or code-audit skill is missing",
               25: "tools/vera_audit/vera_audit.py flags status answers with no same-turn live pull or no ET fetch time"}
    for n in order:
        if n in JUDGMENT and n != 13:
            rows.append((n, JUDGE, [Result(n, JUDGE, JUDGMENT[n])]))
        elif n in ci_only and n != 13:
            rows.append((n, "checked in CI", [Result(n, PASS, ci_only[n])]))
        elif n == 13:
            rows.append((n, "checked in CI", [Result(n, PASS, "CI fails deleted test files or added skip markers without a reason; the rest is judgment")]))
        else:
            rows.append((n, status_of(results[n]), results[n]))
    copy_status = status_of(copies) if copies else PASS
    for n, st, rs in rows:
        if st == JUDGE:
            counts[JUDGE] += 1
        elif st == "checked in CI":
            counts[PASS] += 1
        else:
            counts[st if st in counts else PASS] += 1
    et = dt.timezone(dt.timedelta(hours=-5))
    day = now.astimezone(et).strftime("%Y-%m-%d")
    lines = [f"# Playbook rule check, {day}", "",
             f"**{counts[PASS]} pass, {counts[FAIL]} fail, {counts[NEEDS]} needs input, {counts[JUDGE]} judgment-only.** "
             f"Window: {since.astimezone(et):%Y-%m-%d %H:%M} ET to {now.astimezone(et):%Y-%m-%d %H:%M} ET. Repos: {', '.join(r.split('/')[1] for r in repos)}.", ""]
    for n, st, rs in rows:
        lines.append(f"- #{n} {RULE_NAMES[n]}: **{st}**")
        if st in (JUDGE, "checked in CI"):
            lines.append(f"  - {rs[0].detail}")
            continue
        shown = [r for r in rs if r.status != PASS] or rs[:3]
        for r in shown:
            link = f" [evidence]({r.link})" if r.link else ""
            lines.append(f"  - {r.status}: {r.detail}{link}")
        if not [r for r in rs if r.status != PASS] and len(rs) > 3:
            lines.append(f"  - pass: {len(rs) - 3} more")
    lines.append(f"- Copies of the rule check and merge script: **{copy_status}**")
    for r in [c for c in copies if c.status != PASS] or copies[:2]:
        link = f" [evidence]({r.link})" if r.link else ""
        lines.append(f"  - {r.status}: {r.detail}{link}")
    failed = {}
    for n, st, rs in rows:
        if st == FAIL:
            failed[n] = [f"{r.status}: {r.detail}" for r in rs if r.status == FAIL] or [RULE_NAMES[n]]
    if copy_status == FAIL:
        failed["copies"] = [c.detail for c in copies if c.status == FAIL]
    progress = progress_line(repos, now, sum(len(v) for v in failed.values()))
    lines += ["", progress]
    text = "\n".join(lines) + "\n"
    if getattr(args, "read_only", False):
        print(text)
        return 1 if counts[FAIL] or copy_status == FAIL else 0
    write_failure_notes(failed, day, getattr(args, "failures_dir", None))
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / (args.name or f"rule-check-{day}.md")
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"written: {path}")
    return 1 if counts[FAIL] or copy_status == FAIL else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("pr", help="CI mode on one pull request")
    p.add_argument("--repo")
    p.add_argument("--pr", type=int)
    p.add_argument("--head", help="the 40-character head commit to check (CI passes github.event.pull_request.head.sha)")
    d = sub.add_parser("daily", help="daily audit")
    d.add_argument("--since", help="YYYY-MM-DD (midnight ET) or an ISO time; default last 24 hours")
    d.add_argument("--repos", help="comma-separated owner/name list")
    d.add_argument("--out", default="/workspace/vera-loop/brief-inbox")
    d.add_argument("--name", help="report file name")
    d.add_argument("--todoist-json", default=os.environ.get("TODOIST_JSON"))
    d.add_argument("--registry", default="/workspace/vera-loop/routine-registry.md")
    d.add_argument("--logs-dir", default="/workspace/vera-loop/decision-logs")
    d.add_argument("--transcripts-dir", default="/workspace/vera-loop/brief-inbox")
    d.add_argument("--read-only", action="store_true", help="print the report and progress line; write nothing")
    d.add_argument("--failures-dir", default=None, help="where failure notes go (default $FAILURES_DIR or /workspace/vera-loop/brief-inbox/failures)")
    a = ap.parse_args(argv)
    return run_pr(a) if a.mode == "pr" else run_daily(a)


if __name__ == "__main__":
    sys.exit(main())
