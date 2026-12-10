#!/usr/bin/env python3
"""ship_detect.py — notice a likely ship, and let one line confirm it. No model, read-only on Jira and GitHub.

Daily (scripts/run_scheduled.py task `ship-detect`) it finds launch candidates, writes
state/ship-candidates/<date>.json, keeps the open ones in state/ship-candidates/open.json, and the session-start
notice (scripts/session_notice.py) shows them. Nothing is written to Jira or GitHub. It only reads.

A strong candidate is a ticket or epic that is Done, a linked PR merged to the repo's default branch, and that
repo's deploy signal. A Done ticket with no PR is ignored. The proposed ship date is the latest production deploy of
the linked PRs. A feature behind a flag may sit deployed for weeks while off, so the notice says "code live, ramp
date unknown" until a ramp event says otherwise.

  python3 scripts/ship_detect.py [--root <live>] [--refresh] [--since YYYY-MM-DD] [--tickets tickets.json]
  python3 scripts/ship_detect.py confirm INIT-001 [--date YYYY-MM-DD]   # stage=launched, ship_date, check_back
  python3 scripts/ship_detect.py dismiss INIT-001
  python3 scripts/ship_detect.py ramp INIT-001 --percent 100 [--date YYYY-MM-DD]   # logs a flag ramp event
  python3 scripts/ship_detect.py check-back                              # which launched initiatives are due
  python3 scripts/ship_detect.py migrate [--apply]                       # add ship_date, ramp_log, check_back

Where the ticket status comes from (first that exists): `--tickets` (a JSON list or {"issues": [...]}, each with key,
summary, status, resolved, parent, labels), a read-only Jira REST search when JIRA_BASE_URL, JIRA_EMAIL and
JIRA_API_TOKEN are set (or `jira_base_url` in the config), else nothing: candidates then say the ticket status is
unverified. Config: reference/context/ship-sources.json (kit example: ship-sources.example.json). Standard library only.
"""
from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEW_COLUMNS = ["ship_date", "ramp_log", "check_back"]
DONE_STATUSES = {"done", "closed", "resolved", "complete", "completed", "released"}
FLAG_WORDS = re.compile(
    r"\b(feature[ -]?flag|flagged|behind (?:a )?flag|flag[ -]?gated|launch ?darkly|ld[ -]flag|"
    r"ramp(?:ed|ing)?|rollout|roll-out|dark launch)\b", re.I)
LOOKBACK_DAYS = 30
PR_EXTRA_DAYS = 60
CHECK_BACK_DAYS = 28
OPEN_MAX_AGE_DAYS = 45
CANDIDATES = Path("state") / "ship-candidates"
BAD_ARGS = 2


# ---------------------------------------------------------------- small helpers

def today_date(text: str | None = None) -> dt.date:
    return dt.date.fromisoformat(text) if text else dt.date.today()


def day_of(stamp: str | None) -> str:
    return (stamp or "")[:10]


def pretty(day: str) -> str:
    try:
        parsed = dt.date.fromisoformat(day)
    except ValueError:
        return day or "?"
    return f"{parsed:%b} {parsed.day}"


def key_regex(projects: list[str]) -> re.Pattern:
    names = "|".join(re.escape(name) for name in projects) if projects else r"[A-Za-z][A-Za-z0-9]{1,9}"
    return re.compile(rf"(?<![A-Za-z0-9])({names})-(\d+)(?![0-9])", re.I)


def extract_keys(text: str, pattern: re.Pattern) -> list[str]:
    """Jira keys in any case (`ABC-123`, `abc-124/...`, `XYZ-125:`), upper-cased, in order, no repeats."""
    found: list[str] = []
    for match in pattern.finditer(text or ""):
        key = f"{match.group(1).upper()}-{match.group(2)}"
        if key not in found:
            found.append(key)
    return found


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- config

def load_config(root: Path, path: str | None = None) -> tuple[dict, str]:
    context = root / "reference" / "context"
    for candidate in ([Path(path)] if path else [context / "ship-sources.json", context / "ship-sources.example.json"]):
        if candidate.is_file():
            config = read_json(candidate, None)
            if isinstance(config, dict):
                return config, str(candidate)
    return {"jira_projects": [], "repos": []}, ""


# ---------------------------------------------------------------- GitHub (read-only, through `gh`)

def run_gh(args: list[str]):
    """Run `gh` and return parsed JSON. Raises RuntimeError with the message when it fails."""
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"gh did not run: {error}")
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "gh failed").strip()[:200])
    return json.loads(result.stdout or "null")


def merged_prs(gh, repo: dict, since: str) -> list[dict]:
    branch = repo.get("default_branch") or "main"
    data = gh(["pr", "list", "--repo", repo["github"], "--state", "merged", "--base", branch,
               "--search", f"merged:>={since}", "--limit", "300",
               "--json", "number,title,headRefName,mergedAt,url,mergeCommit,baseRefName"]) or []
    return [item for item in data if (item.get("baseRefName") or branch) == branch]


COMMIT_LOOKUPS_PER_REPO = 60  # `gh pr list --json commits` exceeds GitHub's GraphQL node limit on busy repos, so commits are read per PR


def commit_headlines(gh, repo: dict, number) -> list[str]:
    """First line of each commit message on one PR. Empty when GitHub will not say."""
    try:
        commits = gh(["api", f"repos/{repo['github']}/pulls/{number}/commits?per_page=100"]) or []
    except RuntimeError:
        return []
    return [((item.get("commit") or {}).get("message") or "").split("\n", 1)[0] for item in commits]


def first_successful_deploy(gh, repo: dict, deployments: list[dict], merged_at: str, merge_sha: str, cache: dict) -> str:
    """Earliest production deployment (a success) of this PR's code: the PR's own commit, else the first after merge."""
    ordered = sorted(deployments, key=lambda item: item.get("created_at") or "")
    statuses_by_id = cache.setdefault("statuses", {})
    for deployment in ordered:
        if deployment.get("sha") != merge_sha and (deployment.get("created_at") or "") < merged_at:
            continue
        if deployment["id"] not in statuses_by_id:
            statuses_by_id[deployment["id"]] = gh(["api", f"repos/{repo['github']}/deployments/{deployment['id']}/statuses"]) or []
        statuses = statuses_by_id[deployment["id"]]
        success = [item for item in statuses if item.get("state") == "success"]
        if success:
            return min(item.get("created_at") or deployment.get("created_at") or "" for item in success)
    return ""


def deploy_date(gh, repo: dict, pull: dict, cache: dict) -> tuple[str, str]:
    """(date, note) for one merged PR under the repo's deploy signal. Date is empty when none is found yet."""
    signal = repo.get("deploy_signal") or "production_deployment"
    merged_at = pull.get("mergedAt") or ""
    if signal == "push_to_main":
        return day_of(merged_at), ""
    try:
        if signal == "release_tag":
            if "releases" not in cache:
                cache["releases"] = gh(["api", f"repos/{repo['github']}/releases?per_page=100"]) or []
            later = sorted(item.get("published_at") or "" for item in cache["releases"]
                           if not item.get("draft") and (item.get("published_at") or "") >= merged_at)
            return (day_of(later[0]), "") if later else ("", "no release after the merge yet")
        if "deployments" not in cache:
            environment = urllib.parse.quote(repo.get("environment") or "production")
            cache["deployments"] = gh(["api", f"repos/{repo['github']}/deployments?environment={environment}&per_page=100"]) or []
        sha = (pull.get("mergeCommit") or {}).get("oid") or ""
        stamp = first_successful_deploy(gh, repo, cache["deployments"], merged_at, sha, cache)
        return (day_of(stamp), "") if stamp else ("", "no production deployment after the merge yet")
    except RuntimeError as error:
        return "", f"deploy signal unreadable: {error}"


# ---------------------------------------------------------------- Jira (read-only)

def is_done(ticket: dict) -> bool:
    category = str(ticket.get("status_category") or ticket.get("statusCategory") or "").lower()
    return bool(ticket.get("resolved")) or category == "done" or str(ticket.get("status") or "").strip().lower() in DONE_STATUSES


def normalize_ticket(raw: dict) -> dict:
    """Accept the snapshot shape (key, status, parent) and the Jira REST shape (fields.*)."""
    fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else None
    if fields is None:
        return {"key": (raw.get("key") or "").strip().upper(), "summary": raw.get("summary") or "",
                "status": raw.get("status") or "", "status_category": raw.get("status_category") or "",
                "resolved": day_of(raw.get("resolved") or raw.get("resolutiondate")),
                "parent": ((raw.get("parent") if isinstance(raw.get("parent"), str) else (raw.get("parent") or {}).get("key")) or "").upper(),
                "labels": raw.get("labels") or [], "type": raw.get("type") or ""}
    status = fields.get("status") or {}
    return {"key": (raw.get("key") or "").upper(), "summary": fields.get("summary") or "",
            "status": status.get("name") or "", "status_category": ((status.get("statusCategory") or {}).get("key")) or "",
            "resolved": day_of(fields.get("resolutiondate")),
            "parent": ((fields.get("parent") or {}).get("key") or "").upper(),
            "labels": fields.get("labels") or [], "type": (fields.get("issuetype") or {}).get("name") or ""}


def load_tickets_file(path: str) -> list[dict]:
    payload = read_json(Path(path), [])
    if isinstance(payload, dict):
        payload = payload.get("issues") or payload.get("tickets") or []
    return [normalize_ticket(item) for item in payload if isinstance(item, dict) and item.get("key")]


def jira_search(base_url: str, email: str, token: str, jql: str) -> list[dict]:
    """Read-only GET of /rest/api/3/search/jql. Never a POST, PUT or DELETE."""
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    issues: list[dict] = []
    page = ""
    for _ in range(10):
        query = {"jql": jql, "maxResults": "100", "fields": "summary,status,resolutiondate,parent,issuetype,labels"}
        if page:
            query["nextPageToken"] = page
        request = urllib.request.Request(f"{base_url.rstrip('/')}/rest/api/3/search/jql?{urllib.parse.urlencode(query)}",
                                         headers={"Authorization": f"Basic {auth}", "Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 (fixed https base from config)
            body = json.loads(response.read().decode("utf-8"))
        issues.extend(body.get("issues") or [])
        page = body.get("nextPageToken") or ""
        if not page:
            break
    return [normalize_ticket(item) for item in issues]


class TicketSource:
    """Tickets from a file, from Jira REST when credentials exist, else none. `note` says which, for the output."""

    def __init__(self, config: dict, tickets_file: str | None = None, search=None):
        self.config, self.note, self._search, self._file = config, "", search, None
        if tickets_file:
            self._file = {item["key"]: item for item in load_tickets_file(tickets_file)}
            self.note = f"tickets from {tickets_file}"
        elif search is None:
            base = os.environ.get("JIRA_BASE_URL") or config.get("jira_base_url") or ""
            email, token = os.environ.get("JIRA_EMAIL") or "", os.environ.get("JIRA_API_TOKEN") or ""
            if base and email and token:
                self._search = lambda jql: jira_search(base, email, token, jql)
                self.note = "tickets from Jira REST (read-only)"
            else:
                self.note = ("no ticket source: pass --tickets <file> or set JIRA_BASE_URL, JIRA_EMAIL and JIRA_API_TOKEN; "
                             "candidates say the ticket status is unverified")
        else:
            self.note = "tickets from a search function"

    @property
    def available(self) -> bool:
        return self._file is not None or self._search is not None

    def resolved_since(self, projects: list[str], since: str) -> list[dict]:
        if self._file is not None:
            return [item for item in self._file.values() if is_done(item) and (item["resolved"] or since) >= since]
        if self._search is None:
            return []
        scope = f"project in ({', '.join(projects)}) AND " if projects else ""
        return self._search(f"{scope}resolved >= {since} ORDER BY resolved DESC")

    def lookup(self, keys: list[str], have: dict) -> dict:
        need = [key for key in keys if key not in have]
        if not need:
            return {}
        if self._file is not None:
            return {key: self._file[key] for key in need if key in self._file}
        if self._search is None:
            return {}
        return {item["key"]: item for item in self._search(f"key in ({', '.join(need)})")}


# ---------------------------------------------------------------- roll-up

class Links:
    """state/entity-links.csv: ticket to epic (ticket-epic), initiative to ticket (ticket-initiative), pairs."""

    def __init__(self, rows: list[dict]):
        self.up: dict[str, set] = {}
        self.pair: dict[str, set] = {}
        self.initiatives: dict[str, set] = {}
        for row in rows:
            left, right, kind = (row.get("from") or "").strip().upper(), (row.get("to") or "").strip().upper(), row.get("type")
            if not left or not right or right.endswith(":?"):
                continue
            if kind == "ticket-epic":
                self.up.setdefault(left, set()).add(right)
            elif kind == "paired-tickets":
                self.pair.setdefault(left, set()).add(right)
                self.pair.setdefault(right, set()).add(left)
            elif kind == "ticket-initiative" and left.startswith("INIT-"):
                self.initiatives.setdefault(right, set()).add(left)

    @classmethod
    def load(cls, root: Path) -> "Links":
        path = root / "state" / "entity-links.csv"
        if not path.is_file():
            return cls([])
        with path.open(encoding="utf-8", newline="") as handle:
            return cls(list(csv.DictReader(handle)))

    def chain(self, key: str, tickets: dict) -> list[str]:
        """The ticket, its epics and parents (up to four hops), then one hop of paired tickets."""
        seen, frontier = [key], [key]
        for _ in range(4):
            nxt = []
            for item in frontier:
                parents = set(self.up.get(item, set()))
                if item in tickets and tickets[item].get("parent"):
                    parents.add(tickets[item]["parent"])
                for parent in sorted(parents):
                    if parent not in seen:
                        seen.append(parent)
                        nxt.append(parent)
            frontier = nxt
        for item in list(seen):
            for partner in sorted(self.pair.get(item, set())):
                if partner not in seen:
                    seen.append(partner)
        return seen

    def initiatives_for(self, chain: list[str]) -> list[str]:
        found: list[str] = []
        for item in chain:
            for initiative in sorted(self.initiatives.get(item, set())):
                if initiative not in found:
                    found.append(initiative)
        return found


# ---------------------------------------------------------------- initiatives register

def read_initiatives(root: Path) -> tuple[list[str], list[dict]]:
    path = root / "registers" / "initiatives.csv"
    if not path.is_file():
        return [], []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def save_initiatives(root: Path, fields: list[str], rows: list[dict]) -> str:
    """Rewrite initiatives.csv with the same rows in the same order; the old file is copied to state/backups first."""
    path = root / "registers" / "initiatives.csv"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = root / "state" / "backups" / f"initiatives-{stamp}.csv"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(buffer.getvalue(), encoding="utf-8")
    return str(backup.relative_to(root))


def with_new_columns(fields: list[str], rows: list[dict]) -> tuple[list[str], list[dict], list[str]]:
    added = [name for name in NEW_COLUMNS if name not in fields]
    for row in rows:
        for name in added:
            row.setdefault(name, "")
    return fields + added, rows, added


def ramp_dates(ramp_log: str) -> dict:
    """{'full': 'YYYY-MM-DD' of the first 100% event or ''} from entries like `2026-11-16:100%; 2026-11-09:10%`."""
    full = ""
    for part in (ramp_log or "").split(";"):
        match = re.match(r"\s*(\d{4}-\d{2}-\d{2})\s*:\s*(\d+)\s*%", part)
        if match and int(match.group(2)) >= 100 and (not full or match.group(1) < full):
            full = match.group(1)
    return {"full": full}


# ---------------------------------------------------------------- detection

def detect(root: Path, *, today: dt.date, since: str | None = None, config: dict | None = None, gh=run_gh,
           source: TicketSource | None = None, links: Links | None = None, initiatives: list[dict] | None = None) -> dict:
    config = config if config is not None else load_config(root)[0]
    projects = [name for name in config.get("jira_projects") or []]
    pattern = key_regex(projects)
    since = since or (today - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    pr_since = (dt.date.fromisoformat(since) - dt.timedelta(days=PR_EXTRA_DAYS)).isoformat()
    source = source or TicketSource(config)
    links = links or Links.load(root)
    if initiatives is None:
        initiatives = read_initiatives(root)[1]
    by_init = {row.get("id", ""): row for row in initiatives}
    notes = [source.note] if source.note else []

    resolved = {item["key"]: item for item in source.resolved_since(projects, since)}
    pulls: list[dict] = []
    for repo in config.get("repos") or []:
        if not repo.get("github"):
            continue
        cache: dict = {}
        try:
            repo_pulls = merged_prs(gh, repo, pr_since)
        except RuntimeError as error:
            notes.append(f"{repo.get('name') or repo['github']}: merged PRs unreadable ({error})")
            continue
        lookups = 0
        for pull in repo_pulls:
            keys = extract_keys(" ".join([pull.get("title") or "", pull.get("headRefName") or ""]), pattern)
            if not keys and lookups < COMMIT_LOOKUPS_PER_REPO:
                lookups += 1
                keys = extract_keys(" ".join(commit_headlines(gh, repo, pull.get("number"))), pattern)
                if lookups == COMMIT_LOOKUPS_PER_REPO:
                    notes.append(f"{repo.get('name') or repo['github']}: commit messages read for the first {lookups} PRs "
                                 "with no key in the title or branch; later ones were not checked")
            if not keys:
                continue
            date, note = deploy_date(gh, repo, pull, cache)
            if note:
                notes.append(f"{repo.get('name') or repo['github']} #{pull.get('number')}: {note}")
            pulls.append({"repo": repo.get("name") or repo["github"], "number": pull.get("number"), "title": pull.get("title") or "",
                          "branch": pull.get("headRefName") or "", "url": pull.get("url") or "", "merged_at": pull.get("mergedAt") or "",
                          "keys": keys, "deploy_signal": repo.get("deploy_signal") or "production_deployment", "deployed": date})

    pr_keys = sorted({key for pull in pulls for key in pull["keys"]})
    tickets = dict(resolved)
    tickets.update(source.lookup(pr_keys, tickets))
    parents = sorted({item["parent"] for item in tickets.values() if item.get("parent") and item["parent"] not in tickets})
    tickets.update(source.lookup(parents, tickets))

    units: dict[str, dict] = {}
    covered: set[str] = set()
    for pull in pulls:
        for key in pull["keys"]:
            chain = links.chain(key, tickets)
            covered.update(chain)
            done_items = [item for item in chain if item in tickets and is_done(tickets[item])]
            if source.available and not done_items:
                continue  # a PR with no Done ticket or epic behind it is not evidence of a ship
            owners = links.initiatives_for(chain) or [key]
            for owner in owners:
                unit = units.setdefault(owner, {"id": owner, "kind": "initiative" if owner.startswith("INIT-") else "ticket",
                                                "tickets": [], "done": {}, "prs": []})
                if key not in unit["tickets"]:
                    unit["tickets"].append(key)
                for item in done_items:
                    unit["done"][item] = tickets[item].get("resolved") or ""
                if all(existing["url"] != pull["url"] or existing["repo"] != pull["repo"] for existing in unit["prs"]):
                    unit["prs"].append(pull)

    candidates, ignored = [], []
    for owner, unit in sorted(units.items()):
        initiative = by_init.get(owner)
        if initiative and (initiative.get("ship_date") or "").strip():
            continue
        done = unit["done"]
        if source.available and not any((day or since) >= since for day in done.values()):
            continue  # everything behind it was resolved before the window; an earlier run already had its chance
        flagged_text = " ".join([pull["title"] + " " + pull["branch"] for pull in unit["prs"]] +
                                [tickets[key].get("summary", "") + " " + " ".join(tickets[key].get("labels") or [])
                                 for key in unit["tickets"] if key in tickets])
        ramp_log = ((initiative or {}).get("ramp_log") or "").strip()
        flagged = bool(FLAG_WORDS.search(flagged_text)) or bool(ramp_log)  # a logged ramp means a flag, whatever the ticket text says
        full_ramp = ramp_dates(ramp_log)["full"]
        dates = [pull["deployed"] for pull in unit["prs"]]
        deployed = max(dates) if dates and all(dates) else ""
        strong = source.available and bool(done) and bool(deployed)
        reason = []
        if not source.available:
            reason.append("ticket status unverified (no ticket source)")
        if not deployed:
            reason.append("no deploy signal yet for every linked PR")
        candidates.append({
            "id": owner, "kind": unit["kind"], "name": (initiative or {}).get("name", ""), "strength": "strong" if strong else "weak",
            "tickets": unit["tickets"], "done": done, "prs": unit["prs"], "proposed_ship_date": full_ramp or deployed,
            "code_live_date": deployed, "first_deploy": min(dates) if dates and all(dates) else "", "flagged": flagged and not full_ramp, "ramp_date_known": bool(full_ramp) or not flagged,
            "why_not_strong": "; ".join(reason),
        })
    for key, item in sorted(resolved.items()):
        if key not in covered:
            ignored.append({"key": key, "reason": "Done, no linked PR", "resolved": item.get("resolved", "")})
    return {"generated": today.isoformat(), "since": since, "config_projects": projects, "notes": notes,
            "ticket_source": source.available, "candidates": candidates, "ignored": ignored[:100], "ignored_count": len(ignored)}


def notice_for(candidate: dict) -> str:
    day = pretty(candidate["proposed_ship_date"] or candidate["code_live_date"])
    tail = ", ramp date unknown" if candidate["flagged"] else ""
    label = candidate["id"] + (f" ({candidate['name']})" if candidate.get("name") else "")
    first, last = candidate.get("first_deploy") or "", candidate["code_live_date"]
    # Work that ships as a stream of tickets has no single day; the proposal is the last deploy, so show where the stream began.
    stream = f" (deploys since {pretty(first)})" if first and last and (dt.date.fromisoformat(last) - dt.date.fromisoformat(first)).days >= 7 else ""
    return f"{label}, code live {day}{stream}{tail}" if candidate["flagged"] else f"{label}, live {day}{stream}"


def merge_open(root: Path, result: dict, today: dt.date) -> list[dict]:
    """Keep open candidates until confirmed, dismissed or older than OPEN_MAX_AGE_DAYS; refresh the ones seen again."""
    folder = root / CANDIDATES
    dismissed = set(read_json(folder / "dismissed.json", []))
    previous = {item["id"]: item for item in read_json(folder / "open.json", {}).get("open", [])}
    _fields, rows = read_initiatives(root)
    launched = {row.get("id") for row in rows if (row.get("ship_date") or "").strip()}
    merged: dict[str, dict] = {}
    for candidate in result["candidates"]:
        old = previous.get(candidate["id"], {})
        candidate["first_seen"] = old.get("first_seen") or today.isoformat()
        merged[candidate["id"]] = candidate
    for key, old in previous.items():
        age = (today - dt.date.fromisoformat(old.get("first_seen") or today.isoformat())).days
        if key not in merged and age <= OPEN_MAX_AGE_DAYS:
            merged[key] = old
    open_list = [item for key, item in merged.items() if key not in dismissed and key not in launched]
    for item in open_list:
        item["notice"] = notice_for(item) if item["strength"] == "strong" else ""
    write_json(folder / "open.json", {"updated": today.isoformat(), "open": open_list})
    return open_list


def run_detect(root: Path, args) -> int:
    today = today_date(args.today)
    if args.refresh:
        for script in ("repo_sync.py", "repo_activity.py"):
            command = [sys.executable, str(Path(__file__).resolve().parent / script), "--root", str(root)]
            if script == "repo_sync.py":
                command.append("--quiet")
            subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
    config, config_path = load_config(root, args.config)
    result = detect(root, today=today, since=args.since, config=config, source=TicketSource(config, args.tickets))
    result["config"] = config_path or "none (copy reference/context/ship-sources.example.json to ship-sources.json)"
    if args.out:
        write_json(Path(args.out), result)
        target = args.out
    else:
        target = str(CANDIDATES / f"{today.isoformat()}.json")
        write_json(root / target, result)
        merge_open(root, result, today)
    strong = [item for item in result["candidates"] if item["strength"] == "strong"]
    print(f"wrote {target}")
    print(f"{len(strong)} likely ship(s), {len(result['candidates']) - len(strong)} weak, {result['ignored_count']} Done ticket(s) with no PR ignored")
    for note in result["notes"]:
        print(f"note: {note}")
    for candidate in strong:
        print("  " + candidate["notice"] if candidate.get("notice") else "  " + notice_for(candidate))
    if not args.out:
        check_back(root, today)
    return 0


# ---------------------------------------------------------------- confirm, dismiss, ramp, check-back, migrate

def find_candidate(root: Path, ident: str) -> dict | None:
    for item in read_json(root / CANDIDATES / "open.json", {}).get("open", []):
        if item["id"].upper() == ident.upper():
            return item
    return None


def cmd_confirm(root: Path, args) -> int:
    ident = args.id.upper()
    fields, rows = read_initiatives(root)
    initiative_id = (args.initiative or ident).upper()
    row = next((item for item in rows if item.get("id") == initiative_id), None)
    if row is None:
        print(f"{initiative_id} is not in registers/initiatives.csv. Name the initiative: confirm {ident} --initiative INIT-nnn", file=sys.stderr)
        return BAD_ARGS
    candidate = find_candidate(root, ident)
    day = args.date or (candidate or {}).get("proposed_ship_date") or ""
    if not day:
        print("No proposed ship date for this one. Give it: confirm " + ident + " --date YYYY-MM-DD", file=sys.stderr)
        return BAD_ARGS
    fields, rows, _added = with_new_columns(fields, rows)
    row = next(item for item in rows if item.get("id") == initiative_id)
    row["stage"], row["ship_date"], row["last_updated"] = "launched", day, today_date(args.today).isoformat()
    if not (row.get("check_back") or "").strip():
        row["check_back"] = (dt.date.fromisoformat(day) + dt.timedelta(days=CHECK_BACK_DAYS)).isoformat()
    backup = save_initiatives(root, fields, rows)
    dismiss(root, ident)
    print(f"confirmed {initiative_id}: stage=launched, ship_date={day}, check_back={row['check_back']} (backup {backup}). "
          "Nothing was written to Jira. Start ship-signal's first stage.")
    return 0


def dismiss(root: Path, ident: str) -> None:
    folder = root / CANDIDATES
    listed = read_json(folder / "dismissed.json", [])
    if ident.upper() not in listed:
        write_json(folder / "dismissed.json", sorted([*listed, ident.upper()]))
    opened = read_json(folder / "open.json", {})
    if opened:
        opened["open"] = [item for item in opened.get("open", []) if item["id"].upper() != ident.upper()]
        write_json(folder / "open.json", opened)


def cmd_dismiss(root: Path, args) -> int:
    dismiss(root, args.id)
    print(f"dismissed {args.id.upper()}: it will not be proposed again")
    return 0


def cmd_ramp(root: Path, args) -> int:
    fields, rows = read_initiatives(root)
    ident = args.id.upper()
    if not any(item.get("id") == ident for item in rows):
        print(f"{ident} is not in registers/initiatives.csv", file=sys.stderr)
        return BAD_ARGS
    fields, rows, _added = with_new_columns(fields, rows)
    row = next(item for item in rows if item.get("id") == ident)
    day = args.date or today_date(args.today).isoformat()
    if args.percent is None and not args.note:
        print("ramp needs --percent, or --note when the percentage was not given", file=sys.stderr)
        return BAD_ARGS
    marker = "?" if args.percent is None else f"{args.percent}%"  # "?" is a ramp that started at an unknown percentage; it never counts as full
    entry = f"{day}:{marker}" + (f" {args.note}" if args.note else "")
    row["ramp_log"] = "; ".join(part for part in [row.get("ramp_log", "").strip(), entry] if part)
    if (args.percent or 0) >= 100:
        row["ship_date"] = day
        if not (row.get("check_back") or "").strip():
            row["check_back"] = (dt.date.fromisoformat(row["ship_date"]) + dt.timedelta(days=CHECK_BACK_DAYS)).isoformat()
    row["last_updated"] = today_date(args.today).isoformat()
    backup = save_initiatives(root, fields, rows)
    print(f"logged ramp for {ident}: {entry}" + (f"; ship_date is now {row['ship_date']}" if (args.percent or 0) >= 100 else "") + f" (backup {backup})")
    return 0


def check_back(root: Path, today: dt.date) -> list[dict]:
    """Launched initiatives whose check_back date has come and that have no release folder yet."""
    _fields, rows = read_initiatives(root)
    due = []
    releases = root / "outputs" / "releases"
    existing = [path.name for path in releases.iterdir()] if releases.is_dir() else []
    for row in rows:
        back, ship = (row.get("check_back") or "").strip(), (row.get("ship_date") or "").strip()
        if not back or not ship or back > today.isoformat() or (row.get("stage") or "") not in ("launched", "iterating", "measuring"):
            continue
        release_id = f"{row['id'].lower()}-{ship}"
        if any(name.startswith(row["id"].lower()) for name in existing):
            continue
        due.append({"initiative": row["id"], "name": row.get("name", ""), "ship_date": ship, "check_back": back, "release_id": release_id})
    write_json(root / "state" / "ship-checkbacks.json", {"updated": today.isoformat(), "due": due})
    return due


def cmd_check_back(root: Path, args) -> int:
    due = check_back(root, today_date(args.today))
    print(f"{len(due)} check-back(s) due")
    for item in due:
        print(f"  {item['initiative']}: shipped {item['ship_date']}, check-back {item['check_back']}, release id {item['release_id']}")
    return 0


def cmd_migrate(root: Path, args) -> int:
    fields, rows = read_initiatives(root)
    if not fields:
        print("no registers/initiatives.csv here", file=sys.stderr)
        return BAD_ARGS
    new_fields, new_rows, added = with_new_columns(fields, rows)
    if not added:
        print("initiatives.csv already has ship_date, ramp_log and check_back")
        return 0
    if not args.apply:
        print(f"dry run: would append {', '.join(added)} to registers/initiatives.csv ({len(rows)} rows unchanged, empty cells). Run with --apply.")
        return 0
    backup = save_initiatives(root, new_fields, new_rows)
    print(f"added {', '.join(added)} to registers/initiatives.csv; {len(rows)} rows unchanged (backup {backup})")
    return 0


# ---------------------------------------------------------------- session-start notice

def notice_lines(root: Path | str | None = None, today: dt.date | None = None) -> list[str]:
    """One line per kind for the session-start notice. Empty when there is nothing. Never raises."""
    try:
        root = Path(root or ROOT)
        today = today or dt.date.today()
        lines = []
        strong = [item for item in read_json(root / CANDIDATES / "open.json", {}).get("open", []) if item.get("strength") == "strong"]
        # A busy workspace ships dozens of loose tickets a month. Name the initiatives; count the rest.
        initiatives = [item for item in strong if item.get("kind") == "initiative" or str(item.get("id", "")).startswith("INIT-")]
        loose = len(strong) - len(initiatives)
        loose_text = f"{loose} shipped ticket{'s' if loose > 1 else ''} not tied to an initiative (list: {CANDIDATES}/open.json)"
        if initiatives:
            count = len(initiatives)
            first = initiatives[0]["id"]
            lines.append(f"{count} likely ship{'s' if count > 1 else ''}: " + "; ".join(item.get("notice") or notice_for(item) for item in initiatives[:3]) +
                         f". Say 'confirm ship {first}' to start ship-signal, or 'dismiss ship {first}'." + (f" Also {loose_text}." if loose else ""))
        elif loose:
            lines.append(f"{loose_text[0].upper()}{loose_text[1:]}. Name one to start ship-signal on it.")
        due = read_json(root / "state" / "ship-checkbacks.json", {}).get("due", [])
        if due:
            lines.append("Ship-signal check-back due: " + "; ".join(f"{item['initiative']} (shipped {pretty(item['ship_date'])})" for item in due[:3]) +
                         f". Say 'run ship-signal for {due[0]['initiative']}'.")
        return lines
    except Exception:  # a broken notice must not block a chat
        return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--today", help="YYYY-MM-DD override (put it before the subcommand)")
    parser.add_argument("--since", help="detect: YYYY-MM-DD; default 30 days back")
    parser.add_argument("--config", help="detect: ship-sources.json path")
    parser.add_argument("--tickets", help="detect: tickets JSON (list or {issues: [...]})")
    parser.add_argument("--out", help="detect: write the candidates here and leave state/ship-candidates alone")
    parser.add_argument("--refresh", action="store_true", help="detect: run repo_sync.py and repo_activity.py first")
    sub = parser.add_subparsers(dest="cmd")
    confirm = sub.add_parser("confirm")
    confirm.add_argument("id")
    confirm.add_argument("--date")
    confirm.add_argument("--initiative", help="INIT id when the candidate is a ticket")
    sub.add_parser("dismiss").add_argument("id")
    ramp = sub.add_parser("ramp")
    ramp.add_argument("id")
    ramp.add_argument("--percent", type=int, help="omit when the percentage was not given; a --note is then required")
    ramp.add_argument("--date")
    ramp.add_argument("--note", default="")
    sub.add_parser("check-back")
    sub.add_parser("migrate").add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    root = Path(os.path.expanduser(args.root)).resolve()
    if not root.is_dir():
        print(f"root not found: {root}", file=sys.stderr)
        return BAD_ARGS
    handlers = {"confirm": cmd_confirm, "dismiss": cmd_dismiss, "ramp": cmd_ramp, "check-back": cmd_check_back, "migrate": cmd_migrate}
    return handlers[args.cmd](root, args) if args.cmd in handlers else run_detect(root, args)


if __name__ == "__main__":
    sys.exit(main())
