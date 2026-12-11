#!/usr/bin/env python3
"""branch_sync.py - keep your active local branches up to date with main every morning. Standard library only.

For each repo in ~/.productivity-suite/branch-sync.json (or passed via --repo) it fetches origin, detects
root branches and stacked branches (from open GitHub PR bases plus local commit-graph ancestry), and merges
in topological order (origin/<base> into roots, then each clean parent into its stacked children):

  * non-checked-out branches -> merged in memory via `git merge-tree --write-tree` + `commit-tree` + `update-ref`
                                (zero working-tree thrash, zero temporary worktrees)
  * checked-out clean branch -> merged in place in its worktree
  * checked-out dirty branch (or mid merge/rebase) -> only that branch is skipped; all other branches still sync
  * merge conflicts          -> branch is left untouched and reported with the conflicting files (descendants skip)
  * already up to date       -> left alone

Syncing never pushes, rebases, force-moves, or deletes anything. Retiring dead branches is a separate, explicit step
(--archive-refs / --archive-stale-before): each tip is kept under refs/archive/<date>/<branch> before its head is
deleted, so no commit is lost. By default it syncs all active local branches
(excluding main/master/<base>, backup/archive/release refs, branches whose PR is already closed/merged with
no newer local commits, and standalone branches untouched for >60 days).

    python3 branch_sync.py --init --repo ~/code/my-repo [--base main] [--active-days 60]
    python3 branch_sync.py                                  # run now for configured repos
    python3 branch_sync.py --repo ~/code/my-repo --dry-run  # preview without modifying any ref or fetching
    python3 branch_sync.py --status                         # print the last report
    python3 branch_sync.py --repo ~/code/my-repo --archive-refs 'backup/*' --archive-stale-before 2026-12-09 --keep 'wip/*' --dry-run

Report: ~/.productivity-suite/branch-sync/last-report.md   Log: ~/.productivity-suite/branch-sync/history.jsonl
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("PS_HOME", Path.home() / ".productivity-suite"))
CONFIG = HOME / "branch-sync.json"
OUT_DIR = HOME / "branch-sync"
FETCH_TIMEOUT = 90
GH_TIMEOUT = 15
DEFAULT_ACTIVE_DAYS = 60
DEFAULT_EXCLUDES = ("backup/*", "backups/*", "archive/*", "archived/*", "release/*", "releases/*")


def git(repo, *args, timeout=60, extra_env=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", GIT_MERGE_AUTOEDIT="no")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=8")
    if extra_env:
        env.update(extra_env)
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, env=env)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 124, "", str(exc)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def load_config(path=CONFIG):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    repos = data.get("repos") if isinstance(data, dict) else None
    return repos if isinstance(repos, list) and repos else None


def init_config(repos, patterns=None, base="main", path=CONFIG, excludes=None, active_days=DEFAULT_ACTIVE_DAYS):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = json.loads(path.read_text()).get("repos", [])
    except (OSError, ValueError, AttributeError):
        current = []
    by_path = {r["path"]: r for r in current if isinstance(r, dict) and r.get("path")}
    pats = list(patterns or [])
    excls = list(excludes or [])
    for r in repos:
        resolved = str(Path(r).expanduser().resolve())
        entry = {"path": resolved, "base": base, "patterns": pats}
        if excls:
            entry["excludes"] = excls
        if active_days != DEFAULT_ACTIVE_DAYS:
            entry["active_days"] = active_days
        by_path[resolved] = entry
    path.write_text(json.dumps({"repos": list(by_path.values())}, indent=2) + "\n")
    return list(by_path.values())


def worktrees(repo):
    """{branch: path} for every worktree with a local branch checked out."""
    rc, out, _ = git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return {}
    found, wt_path = {}, None
    for line in out.splitlines():
        if line.startswith("worktree "):
            wt_path = line[9:]
        elif line.startswith("branch refs/heads/") and wt_path:
            found[line[len("branch refs/heads/"):]] = wt_path
    return found


def in_progress(path):
    rc, gitdir, _ = git(path, "rev-parse", "--git-dir")
    if rc != 0:
        return True
    gd = Path(gitdir) if os.path.isabs(gitdir) else Path(path) / gitdir
    return any((gd / n).exists() for n in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD"))


def gh_pr_info(repo, enabled=True):
    """Return (open_pr_base, closed_pr_oids) from `gh pr list`, falling back cleanly to ({}, {}) offline."""
    if not enabled or os.environ.get("PS_NO_GH") == "1" or not shutil.which("gh"):
        return {}, {}
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0")
    try:
        p = subprocess.run(
            ["gh", "pr", "list", "--author", "@me", "--state", "all", "--limit", "200",
             "--json", "headRefName,baseRefName,state,headRefOid"],
            cwd=str(repo), capture_output=True, text=True, timeout=GH_TIMEOUT, env=env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return {}, {}
    if p.returncode != 0 or not p.stdout.strip():
        return {}, {}
    try:
        rows = json.loads(p.stdout)
    except ValueError:
        return {}, {}
    open_base, closed_oids = {}, {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        head = row.get("headRefName") or ""
        state = (row.get("state") or "").upper()
        if not head:
            continue
        if state == "OPEN":
            if head not in open_base and row.get("baseRefName"):
                open_base[head] = row["baseRefName"]
        elif state in ("MERGED", "CLOSED"):
            oid = row.get("headRefOid") or ""
            if oid:
                closed_oids.setdefault(head, set()).add(oid)
    return open_base, closed_oids


def commit_dag_above_base(repo, base_ref, branch_shas):
    """Return {commit_sha: set_of_reachable_commits_above_base} in one git call."""
    unique_shas = sorted(set(branch_shas.values()))
    if not unique_shas:
        return {}
    rc, out, _ = git(repo, "rev-list", "--parents", "^" + base_ref, *unique_shas, timeout=60)
    if rc != 0 or not out:
        return {}
    parents = {}
    lines = out.splitlines()
    for line in lines:
        parts = line.split()
        if parts:
            parents[parts[0]] = [p for p in parts[1:] if p]
    reach = {}
    # Process topological bottom-up (reverse rev-list order) to avoid deep recursion on 1000+ commit branches.
    for line in reversed(lines):
        parts = line.split()
        if not parts:
            continue
        sha = parts[0]
        s = {sha}
        for p in parents.get(sha, ()):
            if p in reach:
                s |= reach[p]
        reach[sha] = s
    # Catch any parent already in `parents` whose order crossed a merge boundary
    changed = True
    while changed:
        changed = False
        for sha, ps in parents.items():
            cur = reach[sha]
            before = len(cur)
            for p in ps:
                if p in reach:
                    cur |= reach[p]
            if len(cur) != before:
                changed = True
    return reach


def detect_stacks(eligible, branch_shas, base, reach, open_pr_base):
    """Return ({branch: parent_or_None}, topo_sorted_branches)."""
    eligible_set = set(eligible)
    protected = {base, "main", "master"}

    def closest_git_parent(b):
        b_sha = branch_shas[b]
        b_reach = reach.get(b_sha)
        if not b_reach:
            return None
        best = None
        for p in eligible:
            p_sha = branch_shas[p]
            if p_sha != b_sha and p_sha in b_reach:
                key = (len(b_reach - reach.get(p_sha, set())), 0 if p in open_pr_base else 1, p)
                if best is None or key < best[0]:
                    best = (key, p)
        return best[1] if best else None

    parent = {}
    from_pr = set()
    for b in eligible:
        pr_base = open_pr_base.get(b)
        if pr_base:
            if pr_base in protected:
                parent[b] = None
                from_pr.add(b)
                continue
            if pr_base in eligible_set and pr_base != b:
                parent[b] = pr_base
                from_pr.add(b)
                continue
        parent[b] = closest_git_parent(b)

    # Guard against cycles (for instance if a stale PR base contradicts local ancestry).
    for b in sorted(eligible):
        seen = {b}
        cur = b
        while parent.get(cur) is not None:
            nxt = parent[cur]
            if nxt in seen:
                drop = cur if cur not in from_pr else b
                parent[drop] = None
                break
            seen.add(nxt)
            cur = nxt

    children = {b: [] for b in eligible}
    roots = []
    for b in sorted(eligible):
        p = parent.get(b)
        if p is None:
            roots.append(b)
        else:
            children[p].append(b)

    topo = []

    def visit(node):
        topo.append(node)
        for child in sorted(children.get(node, ())):
            visit(child)

    for root in roots:
        visit(root)
    if len(topo) < len(eligible):
        seen_topo = set(topo)
        for b in sorted(eligible):
            if b not in seen_topo:
                parent[b] = None
                topo.append(b)
    return parent, topo


def make_dry_env(repo, qdir):
    """Build GIT_OBJECT_DIRECTORY + GIT_ALTERNATE_OBJECT_DIRECTORIES so dry-run writes zero objects to repo."""
    (Path(qdir) / "info").mkdir(exist_ok=True)
    (Path(qdir) / "pack").mkdir(exist_ok=True)
    rc, common, _ = git(repo, "rev-parse", "--git-common-dir")
    gd = (Path(common) if os.path.isabs(common) else (Path(repo) / common)).resolve() if rc == 0 and common else (Path(repo) / ".git").resolve()
    objs = gd / "objects"
    alts = [str(objs)]
    alt_file = objs / "info" / "alternates"
    if alt_file.is_file():
        for raw in alt_file.read_text(errors="replace").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                alts.append(str((Path(line) if os.path.isabs(line) else objs / line).resolve()))
    existing = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "")
    if existing:
        alts.extend(p for p in existing.split(os.pathsep) if p)
    env = {
        "GIT_OBJECT_DIRECTORY": str(qdir),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(alts),
    }
    for k, v in (("GIT_AUTHOR_NAME", "branch-sync"), ("GIT_AUTHOR_EMAIL", "branch-sync@localhost"),
                 ("GIT_COMMITTER_NAME", "branch-sync"), ("GIT_COMMITTER_EMAIL", "branch-sync@localhost")):
        if not os.environ.get(k):
            env[k] = v
    return env


def parse_conflict_files(out):
    lines = [l.strip() for l in out.splitlines()[1:] if l.strip()]
    return [l for l in lines if not l.startswith(("CONFLICT", "Auto-merging", "Informational"))]


def merge_branch(repo, branch, b_sha, upstream_sha, upstream_label, checked_wt, dry, dry_env):
    """Merge upstream_sha into branch. Returns (row_fields, new_effective_sha)."""
    qenv = dry_env if dry else None
    if git(repo, "merge-base", "--is-ancestor", upstream_sha, b_sha, extra_env=qenv)[0] == 0:
        return {"status": "current", "behind": 0, "upstream": upstream_label}, b_sha

    rc_cnt, behind_str, _ = git(repo, "rev-list", "--count", b_sha + ".." + upstream_sha, extra_env=qenv)
    behind = int(behind_str) if rc_cnt == 0 and behind_str.isdigit() else 0

    if checked_wt:
        if in_progress(checked_wt):
            return {"status": "skipped", "behind": behind, "upstream": upstream_label,
                    "note": "a merge or rebase is in progress in " + checked_wt}, b_sha
        if git(checked_wt, "status", "--porcelain", "--untracked-files=no")[1]:
            return {"status": "skipped", "behind": behind, "upstream": upstream_label,
                    "note": "uncommitted changes in " + checked_wt}, b_sha

    # Always test the 3-way merge in memory first via `git merge-tree --write-tree` (zero worktree thrash on conflict).
    rc_mt, mt_out, mt_err = git(
        repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", b_sha, upstream_sha,
        timeout=120, extra_env=qenv,
    )
    if rc_mt == 1:
        files = parse_conflict_files(mt_out)
        row = {"status": "conflict", "behind": behind, "upstream": upstream_label,
               "files": files[:20], "conflict_branch": branch}
        if dry:
            row["note"] = "would conflict"
        return row, b_sha
    if rc_mt != 0 or not mt_out:
        return {"status": "error", "behind": behind, "upstream": upstream_label,
                "note": (mt_err or mt_out)[:200]}, b_sha

    tree_sha = mt_out.splitlines()[0].strip()
    is_ff = git(repo, "merge-base", "--is-ancestor", b_sha, upstream_sha, extra_env=qenv)[0] == 0

    if dry:
        if is_ff:
            sim_sha = upstream_sha
        else:
            rc_c, sim_sha, err_c = git(
                repo, "commit-tree", tree_sha, "-p", b_sha, "-p", upstream_sha,
                "-m", "Update " + branch + " from " + upstream_label, extra_env=qenv,
            )
            if rc_c != 0 or not sim_sha:
                return {"status": "error", "behind": behind, "upstream": upstream_label, "note": err_c[:200]}, b_sha
        return {"status": "would-update", "behind": behind, "upstream": upstream_label}, sim_sha

    if checked_wt:
        msg = "Update from " + (upstream_label.split("/", 1)[-1] if upstream_label.startswith("origin/") else upstream_label)
        rc_m, m_out, m_err = git(checked_wt, "merge", "--no-edit", "-m", msg, upstream_sha, timeout=120)
        if rc_m == 0:
            new_sha = git(repo, "rev-parse", "refs/heads/" + branch)[1] or upstream_sha
            return {"status": "updated", "behind": behind, "upstream": upstream_label}, new_sha
        _, unmerged, _ = git(checked_wt, "diff", "--name-only", "--diff-filter=U")
        files = [f for f in unmerged.splitlines() if f]
        if in_progress(checked_wt):
            git(checked_wt, "merge", "--abort")
        if files:
            return {"status": "conflict", "behind": behind, "upstream": upstream_label,
                    "files": files[:20], "conflict_branch": branch}, b_sha
        status = "skipped" if "untracked working tree files would be overwritten" in m_err else "error"
        return {"status": status, "behind": behind, "upstream": upstream_label,
                "note": (m_err or m_out)[:200]}, b_sha

    # Not checked out anywhere: update the branch ref atomically in memory without creating a worktree.
    if is_ff:
        new_sha = upstream_sha
    else:
        msg = "Update from " + (upstream_label.split("/", 1)[-1] if upstream_label.startswith("origin/") else upstream_label)
        rc_c, new_sha, err_c = git(repo, "commit-tree", tree_sha, "-p", b_sha, "-p", upstream_sha, "-m", msg)
        if rc_c != 0 or not new_sha:
            return {"status": "error", "behind": behind, "upstream": upstream_label, "note": err_c[:200]}, b_sha
    rc_u, _, err_u = git(
        repo, "update-ref", "-m", "branch-sync: merge " + upstream_label,
        "refs/heads/" + branch, new_sha, b_sha,
    )
    if rc_u != 0:
        return {"status": "error", "behind": behind, "upstream": upstream_label, "note": err_u[:200]}, b_sha
    return {"status": "updated", "behind": behind, "upstream": upstream_label}, new_sha


def select_eligible_branches(repo, base, base_ref, patterns, excludes, active_days, use_gh=True):
    """Inspect refs/heads and return (eligible, branch_shas, reach, open_pr_base, stats)."""
    rc, raw, _ = git(repo, "for-each-ref", "--format=%(refname:short)|%(objectname)|%(committerdate:unix)", "refs/heads")
    all_refs = {}
    for line in raw.splitlines() if rc == 0 else []:
        parts = line.split("|")
        if len(parts) == 3 and parts[0]:
            all_refs[parts[0]] = (parts[1], int(parts[2]) if parts[2].isdigit() else 0)

    stats = {
        "total_local": len(all_refs),
        "excluded_base": 0,
        "excluded_pattern": 0,
        "excluded_closed_pr": 0,
        "excluded_stale": 0,
    }
    protected = {base, "main", "master"} if not patterns else {base}
    cands = []
    for name in sorted(all_refs):
        if name in protected:
            stats["excluded_base"] += 1
            continue
        if patterns:
            if not any(fnmatch.fnmatch(name, p) for p in patterns):
                stats["excluded_pattern"] += 1
                continue
            if excludes and any(fnmatch.fnmatch(name, ex) for ex in excludes):
                stats["excluded_pattern"] += 1
                continue
        else:
            eff_excludes = list(DEFAULT_EXCLUDES) + list(excludes or [])
            if any(fnmatch.fnmatch(name, ex) for ex in eff_excludes):
                stats["excluded_pattern"] += 1
                continue
        cands.append(name)

    open_pr_base, closed_pr_oids = gh_pr_info(repo, enabled=use_gh)
    if not patterns and closed_pr_oids:
        kept = []
        for name in cands:
            sha = all_refs[name][0]
            if name not in open_pr_base and name in closed_pr_oids:
                closed_match = sha in closed_pr_oids[name] or any(
                    git(repo, "merge-base", "--is-ancestor", sha, oid)[0] == 0 for oid in closed_pr_oids[name]
                )
                if closed_match:
                    stats["excluded_closed_pr"] += 1
                    continue
            kept.append(name)
        cands = kept

    cand_shas = {name: all_refs[name][0] for name in cands}
    reach = commit_dag_above_base(repo, base_ref, cand_shas)

    if active_days and active_days > 0 and not patterns:
        cutoff = time.time() - (active_days * 86400)
        fresh = {name for name in cands if all_refs[name][1] >= cutoff or name in open_pr_base}
        # Keep any older unmerged branch that an active branch stacks on.
        needed = set(fresh)
        for name in fresh:
            pr_b = open_pr_base.get(name)
            if pr_b in cand_shas:
                needed.add(pr_b)
            n_reach = reach.get(cand_shas[name], set())
            for other in cands:
                if cand_shas[other] in n_reach:
                    needed.add(other)
        stale_dropped = [name for name in cands if name not in needed]
        stats["excluded_stale"] = len(stale_dropped)
        cands = [name for name in cands if name in needed]
        cand_shas = {name: all_refs[name][0] for name in cands}

    return cands, cand_shas, reach, open_pr_base, stats


def sync_repo(cfg, dry=False):
    repo = Path(cfg["path"]).expanduser()
    base = cfg.get("base", "main")
    patterns = cfg.get("patterns") or []
    excludes = cfg.get("excludes") or []
    active_days = cfg.get("active_days", DEFAULT_ACTIVE_DAYS)
    use_gh = cfg.get("use_gh", True)
    res = {"repo": repo.name, "path": str(repo), "branches": [], "error": "", "stats": {}}
    if not (repo / ".git").exists():
        res["error"] = "not a git repo"
        return res

    if not dry:
        rc, _, err = git(repo, "fetch", "origin", timeout=FETCH_TIMEOUT)
        if rc != 0:
            res["error"] = "fetch failed (offline or VPN?): " + err[:150]
            return res

    base_ref = "origin/" + base
    rc_base, base_sha, _ = git(repo, "rev-parse", "--verify", "--quiet", base_ref)
    if rc_base != 0 or not base_sha:
        res["error"] = base_ref + " not found" + (" (run without --dry-run to fetch)" if dry else "")
        return res

    eligible, branch_shas, reach, open_pr_base, stats = select_eligible_branches(
        repo, base, base_ref, patterns, excludes, active_days, use_gh=use_gh,
    )
    parents, topo = detect_stacks(eligible, branch_shas, base, reach, open_pr_base)
    stats["eligible"] = len(eligible)
    stats["roots"] = sum(1 for b in eligible if parents.get(b) is None)
    stats["stacked"] = sum(1 for b in eligible if parents.get(b) is not None)
    res["stats"] = stats

    checked_out = worktrees(repo)
    effective_sha = dict(branch_shas)
    rows_by_branch = {}

    qdir = tempfile.mkdtemp(prefix="branch-sync-dry-") if dry else None
    try:
        dry_env = make_dry_env(repo, qdir) if dry else None
        for b in topo:
            p = parents.get(b)
            row = {"branch": b, "parent": p}
            if p is None:
                fields, new_sha = merge_branch(
                    repo, b, branch_shas[b], base_sha, base_ref, checked_out.get(b), dry, dry_env,
                )
                row.update(fields)
                effective_sha[b] = new_sha
            else:
                p_row = rows_by_branch[p]
                p_status = p_row["status"]
                if p_status == "conflict" or p_row.get("conflict_branch"):
                    src = p_row.get("conflict_branch") or p
                    row.update(status="skipped", upstream=p, conflict_branch=src,
                               note="parent %s had conflicts" % src)
                elif p_status in ("skipped", "error"):
                    row.update(status="skipped", upstream=p,
                               note="parent %s was %s (%s)" % (p, p_status, p_row.get("note", p_status)))
                else:
                    fields, new_sha = merge_branch(
                        repo, b, branch_shas[b], effective_sha[p], p, checked_out.get(b), dry, dry_env,
                    )
                    row.update(fields)
                    effective_sha[b] = new_sha
            rows_by_branch[b] = row
            res["branches"].append(row)
    finally:
        if qdir:
            shutil.rmtree(qdir, ignore_errors=True)

    return res


LOG_DIR = HOME / "logs"
PROTECTED_NAMES = ("main", "master")


def parse_day(text):
    """YYYY-MM-DD -> local-midnight epoch seconds; raises ValueError on a bad date."""
    return datetime.strptime(text, "%Y-%m-%d").timestamp()


def plan_archive(repo, base, globs, stale_before, keep, checked_out):
    """Decide which local branches retire. Returns [{branch, sha, action: archive|refuse, reason}].

    A branch is a candidate when it matches a --archive-refs glob, or when its merge-base with origin/<base> is older than
    --archive-stale-before (it was not rebased onto recent main). --keep globs always win. Base, main/master and any branch
    checked out in a worktree are refused, never archived."""
    rc, raw, _ = git(repo, "for-each-ref", "--format=%(refname:short)|%(objectname)", "refs/heads")
    heads = dict(line.split("|", 1) for line in raw.splitlines() if "|" in line) if rc == 0 else {}
    base_ref = "origin/" + base
    if git(repo, "rev-parse", "--verify", "--quiet", base_ref)[0] != 0:
        base_ref = base
    plan = []
    for name in sorted(heads):
        sha = heads[name]
        if any(fnmatch.fnmatch(name, k) for k in keep or ()):
            continue
        reason = ""
        if any(fnmatch.fnmatch(name, g) for g in globs or ()):
            reason = "matches --archive-refs"
        elif stale_before is not None:
            rc_mb, mb, _ = git(repo, "merge-base", sha, base_ref)
            if rc_mb == 0 and mb:
                _, ts, _ = git(repo, "log", "-1", "--format=%ct", mb)
                if ts.isdigit() and int(ts) < stale_before:
                    reason = "merge-base with %s is older than --archive-stale-before" % base_ref
        if not reason:
            continue
        if name in PROTECTED_NAMES or name == base:
            plan.append({"branch": name, "sha": sha, "action": "refuse", "reason": "base branch"})
        elif name in checked_out:
            plan.append({"branch": name, "sha": sha, "action": "refuse", "reason": "checked out in " + checked_out[name]})
        else:
            plan.append({"branch": name, "sha": sha, "action": "archive", "reason": reason})
    return plan


def archive_branches(repo, plan, day, dry=False, log_dir=None):
    """Lossless retirement: copy each tip to refs/archive/<day>/<branch>, verify it, record a manifest, then delete the head.

    The head is deleted only after the archive ref reads back as the same sha, and only if it still points at that sha.
    Nothing is fetched, pushed or rewritten. Returns the manifest entries (dry run: what would be written)."""
    entries = []
    for item in plan:
        if item["action"] != "archive":
            continue
        name, sha = item["branch"], item["sha"]
        ref = "refs/archive/%s/%s" % (day, name)
        entry = {"branch": name, "sha": sha, "archive_ref": ref,
                 "restore_cmd": "git -C %s branch %s %s" % (repo, name, ref)}
        if dry:
            entry["status"] = "would-archive"
            entries.append(entry)
            continue
        _, existing, _ = git(repo, "rev-parse", "--verify", "--quiet", ref)
        if existing and existing != sha:
            entry["status"] = "error"
            entry["note"] = "%s already exists at a different commit; head kept" % ref
            entries.append(entry)
            continue
        if not existing:
            rc, _, err = git(repo, "update-ref", "-m", "branch-sync: archive " + name, ref, sha, "")
            if rc != 0:
                entry.update(status="error", note=("could not create %s: %s" % (ref, err))[:200])
                entries.append(entry)
                continue
        if git(repo, "rev-parse", "--verify", "--quiet", ref)[1] != sha:
            entry.update(status="error", note="archive ref did not read back; head kept")
            entries.append(entry)
            continue
        rc, _, err = git(repo, "update-ref", "-d", "refs/heads/" + name, sha)
        if rc != 0:
            entry.update(status="error", note=("archived but head not deleted: " + err)[:200])
        else:
            entry["status"] = "archived"
        entries.append(entry)
    if not dry and entries:
        folder = Path(log_dir or LOG_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("branch-archive-%s.json" % day)
        try:
            manifest = json.loads(path.read_text())
        except (OSError, ValueError):
            manifest = {"repo": str(repo), "date": day, "entries": []}
        if not isinstance(manifest, dict) or "entries" not in manifest:
            manifest = {"repo": str(repo), "date": day, "entries": []}
        manifest["entries"].extend(entries)
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    return entries


def run_archive(repo, base, globs, stale_before, keep, day, dry):
    repo = Path(repo).expanduser()
    plan = plan_archive(repo, base, globs, stale_before, keep, worktrees(repo))
    entries = archive_branches(repo, plan, day, dry=dry)
    lines = ["# Branch archive, %s%s" % (day, " (dry run)" if dry else ""), "", "Repo: %s" % repo, ""]
    for item in plan:
        if item["action"] == "refuse":
            lines.append("- kept %s: %s" % (item["branch"], item["reason"]))
    for e in entries:
        lines.append("- %s %s -> %s%s" % (e["status"], e["branch"], e["archive_ref"], (" (" + e["note"] + ")") if e.get("note") else ""))
    if not entries:
        lines.append("- Nothing to archive.")
    if not dry and entries:
        lines += ["", "Manifest: %s" % (LOG_DIR / ("branch-archive-%s.json" % day)), "Restore one: git branch <name> refs/archive/%s/<name>" % day]
    return "\n".join(lines), entries


def render(results, dry):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = ["# Branch sync, " + now + (" (dry run)" if dry else ""), ""]
    needs = []
    for r in results:
        lines.append("## " + r["repo"])
        if r["error"]:
            lines.append("- Could not run: " + r["error"])
            needs.append(r["repo"] + ": " + r["error"])
            lines.append("")
            continue
        st = r.get("stats") or {}
        if st:
            excl_bits = []
            if st.get("excluded_base"):
                excl_bits.append("%d base" % st["excluded_base"])
            if st.get("excluded_pattern"):
                excl_bits.append("%d backup/excluded" % st["excluded_pattern"])
            if st.get("excluded_closed_pr"):
                excl_bits.append("%d closed/merged PR" % st["excluded_closed_pr"])
            if st.get("excluded_stale"):
                excl_bits.append("%d inactive" % st["excluded_stale"])
            excl_note = (" (excluded: " + ", ".join(excl_bits) + ")") if excl_bits else ""
            lines.append("- Eligible branches: %d of %d (%d roots, %d stacked)%s." % (
                st.get("eligible", len(r["branches"])), st.get("total_local", len(r["branches"])),
                st.get("roots", 0), st.get("stacked", 0), excl_note,
            ))
        if not r["branches"]:
            lines.append("- No eligible local branches found.")
        for b in r["branches"]:
            s = b["status"]
            parent = b.get("parent")
            upstream = b.get("upstream") or (parent if parent else "origin/main")
            label = "%s (stacked on %s)" % (b["branch"], parent) if parent else b["branch"]
            if s == "conflict":
                lines.append(
                    "- **%s: needs your decision.** Merging `%s` conflicts in: %s. "
                    "The branch was left untouched. Open it and run `git merge %s` to resolve."
                    % (label, upstream, ", ".join(b.get("files") or ["(unknown)"]), upstream)
                )
                needs.append(r["repo"] + "/" + b["branch"])
            elif s == "updated":
                lines.append("- %s: brought up to date (%d new commits from `%s`). Not pushed."
                             % (label, b.get("behind", 0), upstream))
            elif s == "would-update":
                lines.append("- %s: would merge %d commits from `%s`."
                             % (label, b.get("behind", 0), upstream))
            elif s == "current":
                lines.append("- %s: already up to date." % label)
            else:
                lines.append("- %s: %s. %s" % (label, s, b.get("note", "")))
                if s == "error":
                    needs.append(r["repo"] + "/" + b["branch"])
        lines.append("")
    return "\n".join(lines), needs


def notify(text):
    if sys.platform == "darwin" and shutil.which("osascript"):
        msg = text.replace("\\", "").replace('"', "'")[:200]
        subprocess.run(["osascript", "-e", 'display notification "%s" with title "Branch sync"' % msg], capture_output=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--init", action="store_true", help="write or extend the config, then exit")
    ap.add_argument("--repo", action="append", default=[], help="repo clone path (repeatable)")
    ap.add_argument("--pattern", action="append", default=[], help="optional branch glob filter (default: all active branches)")
    ap.add_argument("--exclude", action="append", default=[], help="optional branch glob to skip")
    ap.add_argument("--base", default="main", help="base branch on origin (default: main)")
    ap.add_argument("--active-days", type=int, default=None, help="skip standalone branches untouched for >N days (default: 60)")
    ap.add_argument("--all-ages", action="store_true", help="include branches of any age (sets --active-days 0)")
    ap.add_argument("--no-gh", action="store_true", help="do not query `gh pr list` for stacked PR bases")
    ap.add_argument("--dry-run", action="store_true", help="preview merges via git merge-tree without touching refs or fetching")
    ap.add_argument("--no-notify", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--archive-refs", nargs="+", metavar="GLOB", default=[],
                    help="retire local branches matching these globs: keep the tip under refs/archive/<date>/<branch>, then delete the head")
    ap.add_argument("--archive-stale-before", metavar="YYYY-MM-DD", default="",
                    help="retire local branches whose merge-base with origin/<base> is older than this date (not rebased since)")
    ap.add_argument("--keep", action="append", default=[], metavar="GLOB", help="with the archive flags: never retire these")
    ap.add_argument("--archive-date", metavar="YYYY-MM-DD", default="", help="name the archive folder (default: today)")
    a = ap.parse_args(argv)

    if a.archive_refs or a.archive_stale_before:
        if len(a.repo) != 1:
            print("the archive flags need exactly one --repo", file=sys.stderr)
            return 2
        try:
            stale = parse_day(a.archive_stale_before) if a.archive_stale_before else None
            day = a.archive_date or datetime.now().strftime("%Y-%m-%d")
            parse_day(day)
        except ValueError:
            print("dates must be YYYY-MM-DD", file=sys.stderr)
            return 2
        text, entries = run_archive(a.repo[0], a.base, a.archive_refs, stale, a.keep, day, a.dry_run)
        print(text)
        return 1 if any(e.get("status") == "error" for e in entries) else 0

    active_days = 0 if a.all_ages else (a.active_days if a.active_days is not None else DEFAULT_ACTIVE_DAYS)

    if a.status:
        f = OUT_DIR / "last-report.md"
        print(f.read_text() if f.exists() else "No report yet.")
        return 0
    if a.init:
        if not a.repo:
            print("--init needs at least one --repo", file=sys.stderr)
            return 2
        cfg = init_config(a.repo, a.pattern, a.base, excludes=a.exclude, active_days=active_days)
        print("Config:", CONFIG)
        for c in cfg:
            scope = "patterns=%s" % c["patterns"] if c.get("patterns") else "branches=all active"
            print("  %s  base=%s  %s" % (c["path"], c["base"], scope))
        return 0

    if a.repo:
        repos = [{
            "path": str(Path(r).expanduser().resolve()),
            "base": a.base,
            "patterns": list(a.pattern),
            "excludes": list(a.exclude),
            "active_days": active_days,
            "use_gh": not a.no_gh,
        } for r in a.repo]
    else:
        repos = load_config()
        if not repos:
            print("Branch sync is not set up. Run: python3 branch_sync.py --init --repo <path>")
            return 0
        if a.pattern or a.exclude or a.all_ages or a.active_days is not None or a.no_gh:
            overridden = []
            for c in repos:
                item = dict(c)
                if a.pattern:
                    item["patterns"] = list(a.pattern)
                if a.exclude:
                    item["excludes"] = list(a.exclude)
                if a.all_ages or a.active_days is not None:
                    item["active_days"] = active_days
                if a.no_gh:
                    item["use_gh"] = False
                overridden.append(item)
            repos = overridden

    results = [sync_repo(c, a.dry_run) for c in repos]
    text, needs = render(results, a.dry_run)
    print(text)
    if not a.dry_run:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "last-report.md").write_text(text + "\n")
        with open(OUT_DIR / "history.jsonl", "a") as fh:
            fh.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "results": results}) + "\n")
        if needs and not a.no_notify:
            notify("%d need you: %s. See %s" % (len(needs), "; ".join(needs)[:120], OUT_DIR / "last-report.md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
