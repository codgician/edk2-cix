#!/usr/bin/env python3
"""Track the upstreams of this firmware in one GitHub issue per range.

    upstream_watch.py check --build-dirs FILE --cache DIR [--evidence DIR] [--publish]
    upstream_watch.py render --evidence DIR --result FILE --out DIR

`check` fetches the SOURCES below without file contents into CACHE and compares
them with the pins of HEAD of this checkout. A range is a branch or tag with
commits our pin lacks; for tianocore, a stable tag after TIANOCORE_SINCE that
our edk2 lacks, with its commits that touch a directory our image is built from
(FILE: fv/build-dirs.txt of a scripts/firmware.nix build); and the published
tianocore security advisories. The issues labelled `upstream` are the state:
each names its range and the tip and pin it describes. A moved tip updates the
issue, comments the new commits and reopens it; closing an issue acknowledges
its commits; an issue whose commits our pin now contains is closed. Without
--publish nothing is written to GitHub; the planned changes are printed.

--evidence writes, for every range with new commits to triage, range.json and
their patches, and prompt.md for the triage agent. `render` validates the
agent's result against that evidence and writes one comment per issue to
OUT/<issue>.md; anything that does not validate is dropped.
"""
import argparse
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

REPO = "codgician/edk2-cix"
LABEL = "upstream"
# id, repository, ref kind, ref glob, our pin (submodule, "." or a fixed commit), triage
SOURCES = [
    ("radxa-edk2-platforms", "radxa/edk2-platforms", "heads", "cix_p1_dev_*", "src/edk2-platforms", True),
    ("radxa-edk2-non-osi", "radxa/edk2-non-osi", "heads", "cix_p1_dev_*", "src/edk2-non-osi", True),
    ("radxa-edk2", "radxa/edk2", "heads", "cix_p1_dev_*", "src/edk2", True),
    ("radxa-pkg-edk2-cix", "radxa-pkg/edk2-cix", "tags", "*", ".", True),
    # GPL-3.0: an idea source only. Subjects and paths, never its code.
    ("neol00-edk2-cix-unlocked", "Neol00/edk2-cix-unlocked", "heads", "main",
     "28cb8dd471385e4cebe3da1d2aa9fae0b22dd367", False),
]
TIANOCORE_SINCE = "edk2-stable202511"
PROMPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "upstream", "triage-prompt.md")
CLASSES = ("already-in-tree", "security", "functional", "conflicts", "irrelevant")
MAX_ROWS, MAX_TRIAGE, MAX_PATCH = 150, 100, 200_000
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}


def git(*args, cwd=None, check=True):
    result = subprocess.run(["git", *args], check=False, cwd=cwd, env=ENV, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"git {' '.join(args[:4])}: {result.stderr.strip()}")
    return result.stdout.strip()


def cache_repo(root, name):
    path = os.path.join(root, f"{name}.git")
    if not os.path.isdir(path):
        git("init", "--quiet", "--bare", path)
    return path


def fetch(cache, url, *refspecs):
    """Fetch commits and trees; blobs arrive on demand from the promisor remotes."""
    remote = re.sub(r"\W+", "-", url.removeprefix("https://github.com/"))
    if remote not in git("remote", cwd=cache).split():
        git("remote", "add", remote, url, cwd=cache)
        git("config", f"remote.{remote}.promisor", "true", cwd=cache)
        git("config", f"remote.{remote}.partialclonefilter", "blob:none", cwd=cache)
    git("fetch", "--quiet", "--no-tags", "--force", "--filter=blob:none", remote, *refspecs, cwd=cache)


def has_commit(cache, rev):
    return subprocess.run(["git", "cat-file", "-e", f"{rev}^{{commit}}"], check=False, cwd=cache,
                          capture_output=True, env={**ENV, "GIT_NO_LAZY_FETCH": "1"}).returncode == 0


def log(cache, *revs, paths=()):
    out = git("log", "--no-merges", "--no-renames", "--name-only", "--format=%x1e%H%x1f%s", *revs, "--", *paths,
              cwd=cache)
    commits = []
    for record in filter(None, out.split("\x1e")):
        header, _, files = record.partition("\n")
        sha, subject = header.split("\x1f", 1)
        commits.append({"sha": sha, "subject": subject, "files": [f for f in files.splitlines() if f]})
    return commits


def version(name):
    return tuple(int(n) for n in re.findall(r"\d+", name))


def our_pin(cache, pin):
    """Our commit for a source, fetched from our fork when the upstream lacks it."""
    if re.fullmatch(r"[0-9a-f]{40}", pin):
        return pin
    sha = git("rev-parse", f"HEAD:{pin}" if pin != "." else "HEAD")
    if not has_commit(cache, sha):
        url = (git("config", "--blob", "HEAD:.gitmodules", f"submodule.{pin}.url") if pin != "."
               else f"https://github.com/{REPO}.git")
        fetch(cache, url, sha)
    return sha


def find_ranges(args, dirs):
    ranges = []
    for ident, repo, kind, glob, pin, triage in SOURCES:
        cache = cache_repo(args.cache, repo.split("/")[1])
        fetch(cache, f"https://github.com/{repo}.git", f"+refs/{kind}/{glob}:refs/{ident}/{glob}")
        ours = our_pin(cache, pin)
        found = []
        for line in git("for-each-ref", "--format=%(refname:lstrip=2) %(*objectname) %(objectname)",
                        f"refs/{ident}", cwd=cache).splitlines():
            ref, tip, *_ = line.split()
            found.append({"key": f"{ident}/{ref}", "repo": repo, "ref": ref, "tip": tip, "pin": ours,
                          "cache": cache, "triage": triage, "commits": log(cache, tip, f"^{ours}"),
                          "title": f"Upstream: {repo} {ref}", "what": "commits are not in our pin"})
        # Tags older than the newest one we contain are superseded releases.
        newest = max((version(r["ref"]) for r in found if not r["commits"]), default=())
        ranges += [r for r in found if kind == "heads" or not r["commits"] or version(r["ref"]) > newest]

    cache = cache_repo(args.cache, "edk2")
    fetch(cache, "https://github.com/tianocore/edk2.git", "+refs/tags/edk2-stable*:refs/tianocore/edk2-stable*")
    ours = our_pin(cache, "src/edk2")
    tags = sorted(git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/tianocore", cwd=cache).split(),
                  key=version)
    for previous, tag in itertools.pairwise(tags):
        if version(tag) <= version(TIANOCORE_SINCE):
            continue
        tip = git("rev-parse", f"refs/tianocore/{tag}^{{commit}}", cwd=cache)
        contained = subprocess.run(["git", "merge-base", "--is-ancestor", tip, ours], check=False,
                                   cwd=cache).returncode == 0
        commits = [] if contained else log(cache, f"refs/tianocore/{previous}..{tip}", paths=dirs)
        ranges.append({"key": f"tianocore-edk2/{tag}", "repo": "tianocore/edk2", "ref": tag, "tip": tip,
                       "pin": ours, "cache": cache, "triage": True, "commits": commits,
                       "title": f"Upstream: tianocore/edk2 {tag}",
                       "what": f"commits since `{previous}` touch directories our image is built from"})
    return ranges


def api(method, url, body=None):
    token = os.environ.get("GH_TOKEN")
    request = urllib.request.Request(
        url if url.startswith("https:") else f"https://api.github.com{url}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(request, timeout=60) as response:
        link = re.search(r'<([^>]+)>;\s*rel="next"', response.headers.get("Link", ""))
        return json.load(response), link and link.group(1)


def paged(url):
    items = []
    while url:
        page, url = api("GET", url)
        items += page
    return items


def md(text):
    """Untrusted upstream text, safe in a Markdown table: no HTML, mentions, links or pipes."""
    text = re.sub(r"[\x00-\x1f]", " ", str(text))
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")
    return text.replace("@", "@\u200b").replace("`", "'").replace("://", ":\u200b//")[:200]


def table(repo, commits):
    rows = ["| Commit | Subject | Files |", "| --- | --- | --- |"]
    for c in commits[:MAX_ROWS]:
        files = ", ".join(f"`{md(f)}`" for f in c["files"][:4]) + (f" +{len(c['files']) - 4}" if len(c["files"]) > 4 else "")
        rows.append(f"| [`{c['sha'][:10]}`](https://github.com/{repo}/commit/{c['sha']}) | {md(c['subject'])} | {files} |")
    if len(commits) > MAX_ROWS:
        rows.append(f"| … | {len(commits) - MAX_ROWS} more | |")
    return "\n".join(rows)


def advisories(dirs):
    names = {d.rsplit("/", 1)[-1] for d in dirs} | {d.split("/")[0] for d in dirs}
    rows = ["| Advisory | Severity | Summary | Vulnerable | Patched | Names our build |", "| --- | --- | --- | --- | --- | --- |"]
    ids = []
    for a in sorted(paged("/repos/tianocore/edk2/security-advisories?state=published&per_page=100"),
                    key=lambda a: a["published_at"] or ""):
        text = f"{a.get('summary')}\n{a.get('description')}"
        hits = sorted(n for n in names if re.search(rf"\b{re.escape(n)}\b", text))
        vulns = a.get("vulnerabilities") or []
        ids.append(a["ghsa_id"])
        rows.append(f"| [{a['ghsa_id']}]({a['html_url']}) {a.get('cve_id') or ''} | {a['severity']} "
                    f"| {md(a['summary'])} | {md('; '.join(v.get('vulnerable_version_range') or '' for v in vulns))} "
                    f"| {md('; '.join(v.get('patched_versions') or '' for v in vulns))} | {md(', '.join(hits[:5])) or '-'} |")
    return ids, rows


def body(r):
    head = [f"<!-- upstream-watch:key={r['key']} -->", f"<!-- upstream-watch:tip={r['tip']} pin={r['pin']} -->", ""]
    if r["key"].startswith("neol00"):
        head += ["> GPL-3.0 at its root: an idea source only. Never copy its code.", ""]
    summary = (f"`{r['ref']}` of [{r['repo']}](https://github.com/{r['repo']}) at `{r['tip'][:10]}`: "
               f"{len(r['commits'])} {r['what']} (`{r['pin'][:10]}`).")
    return "\n".join([*head, summary, "", table(r["repo"], r["commits"])])


def plan(args, ranges, dirs, issues):
    """(action, issue, payload, range, new commits) for every change to GitHub."""
    actions = []
    for r in ranges:
        issue = issues.get(r["key"])
        marks = dict(re.findall(r"(tip|pin)=([0-9a-f]{40})", issue["body"])) if issue else {}
        if not r["commits"]:
            if issue and issue["state"] == "open":
                note = f"Our pin `{r['pin'][:10]}` contains `{r['ref']}` at `{r['tip'][:10]}`."
                actions.append(("close", issue, note, r, []))
            continue
        title = f"{r['title']} ({len(r['commits'])} commits)"
        if not issue:
            actions.append(("create", None, {"title": title, "body": body(r), "labels": [LABEL]}, r, r["commits"]))
        elif (marks.get("tip"), marks.get("pin")) != (r["tip"], r["pin"]):
            old = marks.get("tip")
            new = [] if old in (None, r["tip"]) or not has_commit(r["cache"], old) else \
                log(r["cache"], r["tip"], f"^{r['pin']}", f"^{old}")
            update = {"title": title, "body": body(r), **({"state": "open"} if new else {})}
            actions.append(("update", issue, update, r, new))
            if new:
                note = f"`{r['ref']}` moved `{old[:10]}` → `{r['tip'][:10]}`: {len(new)} new commits."
                actions.append(("comment", issue, f"{note}\n\n{table(r['repo'], new)}", r, []))
    ids, rows = advisories(dirs)
    issue = issues.get("tianocore-edk2/advisories")
    seen = set(re.findall(r"GHSA-[\w-]+", issue["body"])) if issue else set()
    text = "\n".join(["<!-- upstream-watch:key=tianocore-edk2/advisories -->", "",
                      "Published [tianocore/edk2 security advisories](https://github.com/tianocore/edk2/security/advisories).",
                      "\"Names our build\": module or package names of our build in the advisory text.", "", *rows])
    fresh = [row for ident, row in zip(ids, rows[2:]) if ident not in seen]
    if not issue:
        actions.append(("create", None, {"title": "Upstream: tianocore/edk2 security advisories", "body": text,
                                         "labels": [LABEL]}, None, []))
    elif fresh:
        actions.append(("update", issue, {"body": text, "state": "open"}, None, []))
        actions.append(("comment", issue, "\n".join([f"{len(fresh)} new advisories:", "", *rows[:2], *fresh]), None, []))
    return actions


def write_evidence(directory, r, number, new):
    slug = os.path.join(directory, re.sub(r"[^\w.-]", "_", r["key"]))
    os.makedirs(os.path.join(slug, "patches"), exist_ok=True)
    todo = new[:MAX_TRIAGE]
    for c in todo:
        with open(os.path.join(slug, "patches", f"{c['sha'][:12]}.patch"), "w") as out:
            out.write(git("format-patch", "--stdout", "-1", c["sha"], cwd=r["cache"])[:MAX_PATCH])
    with open(os.path.join(slug, "range.json"), "w") as out:
        json.dump({"id": r["key"], "issue": number, "repo": r["repo"], "ref": r["ref"], "tip": r["tip"],
                   "pin": r["pin"], "commits": r["commits"], "to_classify": [c["sha"] for c in todo]}, out, indent=1)


def check(args):
    with open(args.build_dirs) as f:
        dirs = sorted({line.strip().rsplit("/", 1)[0] for line in f if "/" in line})
    issues = {}
    for issue in paged(f"/repos/{REPO}/issues?state=all&labels={LABEL}&per_page=100"):
        key = re.search(r"<!-- upstream-watch:key=(\S+) -->", issue.get("body") or "")
        if key and "pull_request" not in issue:
            issues[key.group(1)] = issue
    triaged = []
    for action, issue, payload, r, new in plan(args, find_ranges(args, dirs), dirs, issues):
        label = f"#{issue['number']}" if issue else "new issue"
        print(f"{action} {label}: {payload['title'] if isinstance(payload, dict) and 'title' in payload else ''}"
              f"{' (' + str(len(new)) + ' new)' if new else ''}")
        if not args.publish:
            print("  " + (payload if isinstance(payload, str) else payload["body"]).replace("\n", "\n  "))
        elif action == "close":
            api("POST", f"/repos/{REPO}/issues/{issue['number']}/comments", {"body": payload})
            api("PATCH", f"/repos/{REPO}/issues/{issue['number']}", {"state": "closed", "state_reason": "completed"})
        elif action == "comment":
            api("POST", f"/repos/{REPO}/issues/{issue['number']}/comments", {"body": payload})
        else:
            issue = api(*(("POST", f"/repos/{REPO}/issues") if action == "create" else
                          ("PATCH", f"/repos/{REPO}/issues/{issue['number']}")), payload)[0]
        if args.evidence and r and r["triage"] and new:
            write_evidence(args.evidence, r, issue["number"] if issue else None, new)
            triaged.append(r["key"])
    if args.evidence and triaged:
        with open(PROMPT) as f, open(os.path.join(args.evidence, "prompt.md"), "w") as out:
            out.write(f.read() + "\n## Ranges\n\n" + "".join(f"- `{key}`\n" for key in triaged))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"triage={'true' if triaged else 'false'}\n")


def clean(text, limit):
    return md(re.sub(r"https?://\S+", "[link removed]", re.sub(r"\s+", " ", str(text)).strip())[:limit])


def render(args):
    try:
        with open(args.result) as f:
            answers = {r["id"]: r for r in json.load(f)["ranges"] if isinstance(r, dict)}
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"invalid triage result: {error}", file=sys.stderr)
        answers = {}
    os.makedirs(args.out, exist_ok=True)
    for name in sorted(os.listdir(args.evidence)):
        path = os.path.join(args.evidence, name, "range.json")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            r = json.load(f)
        if r["issue"] is None:
            continue
        subjects = {c["sha"]: c["subject"] for c in r["commits"] if c["sha"] in r["to_classify"]}
        answer = answers.get(r["id"]) if isinstance(answers.get(r["id"]), dict) else {}
        rows = {}
        for entry in answer.get("commits") if isinstance(answer.get("commits"), list) else []:
            sha = entry.get("sha") if isinstance(entry, dict) else None
            listed = entry.get("classes") if isinstance(sha, str) and sha in subjects else None
            classes = [c for c in CLASSES if c in listed] if isinstance(listed, list) else []
            if classes and not {"irrelevant", "already-in-tree"} <= set(classes) and sha not in rows:
                listed = entry.get("rules") if isinstance(entry.get("rules"), list) else []
                rules = sorted({n for n in listed if type(n) is int and 1 <= n <= 11})
                rows[sha] = (f"| [`{sha[:10]}`](https://github.com/{r['repo']}/commit/{sha}) | {md(subjects[sha])} "
                             f"| {', '.join(classes)} | {', '.join(map(str, rules)) or '-'} "
                             f"| {clean(entry.get('reason', ''), 300)} |")
        missing = [sha for sha in r["to_classify"] if sha not in rows]
        text = [f"**AI triage** of `{r['ref']}` at `{r['tip'][:10]}` by a read-only agent: advisory, verify before "
                + "acting. Rule numbers refer to `.github/upstream/policy.md`.", ""]
        if answer.get("summary"):
            text += [f"> {clean(answer['summary'], 600)}", ""]
        if rows:
            text += ["| Commit | Subject | Classes | Rules | Reason |", "| --- | --- | --- | --- | --- |", *rows.values(), ""]
        if missing:
            text.append(f"Not classified ({len(missing)}): " + ", ".join(f"`{s[:10]}`" for s in missing))
        with open(os.path.join(args.out, f"{int(r['issue'])}.md"), "w") as out:
            out.write("\n".join(text)[:60000] + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check")
    c.add_argument("--build-dirs", required=True)
    c.add_argument("--cache", required=True)
    c.add_argument("--evidence")
    c.add_argument("--publish", action="store_true")
    r = sub.add_parser("render")
    r.add_argument("--evidence", required=True)
    r.add_argument("--result", required=True)
    r.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.command == "check":
        if args.evidence:
            shutil.rmtree(args.evidence, ignore_errors=True)
            os.makedirs(args.evidence)
        check(args)
    else:
        render(args)


if __name__ == "__main__":
    main()
