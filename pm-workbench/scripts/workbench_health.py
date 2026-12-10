#!/usr/bin/env python3
"""Deterministic numbers for /report workbench-health. The command narrates; this script counts,
so the model never estimates its own usage. Stdlib only."""
import os, csv, glob, datetime, collections, re
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(root)
now = datetime.datetime.now()
import json
cmds = sorted(os.path.basename(p)[:-3] for p in glob.glob('.claude/commands/*.md'))
# Workflows behind the cluster commands are logged as cluster:workflow (see .claude/workflows/routes.json).
try:
    _clusters = json.load(open('.claude/workflows/routes.json', encoding='utf-8')).get('clusters', {})
except Exception:
    _clusters = {}
cmds = [c for c in cmds if c not in _clusters]  # routers are logged as their workflows
cmds += sorted(f"{c}:{w}" for c, ws in _clusters.items() for w in ws)
if not _clusters:  # no routes file: fall back to the old layout
    cmds += sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob('.claude/skills/*/SKILL.md'))
runs, blocked, failed = collections.Counter(), [], []
last = {}
# One name per workflow. The run log holds the same workflow under several spellings: the router form
# (capture:process-inbox), a bare or slashed name (process-inbox, capture/process-inbox), the scheduler's task
# (scheduled:inbox-watch) and todo subcommands. Map every spelling to the router form before counting.
_short = {w: f"{c}:{w}" for c, ws in _clusters.items() for w in ws}
SCHEDULED = {'inbox-watch': 'capture:process-inbox', 'process-inbox': 'capture:process-inbox',
             'daily-brief': 'brief:daily-brief', 'todo-sweep': 'todo', 'todo-propose-queue': 'todo',
             'weekly-update-draft': 'report:weekly-update', 'okr-refresh': 'report:okr-refresh',
             'jira-reconcile': 'sync:jira-reconcile', 'discovery-delta': 'discover:discovery',
             'monthly-review': 'report:monthly-review', 'workbench-health': 'report:workbench-health'}


def canonical(name):
    n = (name or '').strip().lstrip('/').replace('/', ':')
    if not n:
        return ''
    head, _, tail = n.partition(':')
    if head == 'scheduled':
        return SCHEDULED.get(tail.split()[0], n)
    if head in ('todo', 'quick-close'):
        return head
    if head in _clusters and tail.split(' ')[0] in _clusters[head]:
        return f"{head}:{tail.split(' ')[0]}"
    if n in _short:
        return _short[n]
    if tail and tail.split(' ')[0] in _short:  # report:strategy-refresh written under another cluster or a label
        return _short[tail.split(' ')[0]]
    return n


if os.path.exists('logs/run-log.csv'):
    for r in csv.DictReader(open('logs/run-log.csv', encoding='utf-8', errors='replace')):
        w = canonical(r.get('workflow'))
        if not w: continue
        runs[w] += 1; last[w] = max(last.get(w, ''), r.get('timestamp', ''))
        s = (r.get('success') or '').lower()
        if s == 'blocked' or 'BLOCKED' in (r.get('note') or ''): blocked.append(r)
        elif s and s not in ('ok', 'true', 'yes', '1', 'success'): failed.append(r)
# Runs the log never saw. A chat that runs a workflow in plain language does not start with a /command, so the
# Stop hook logs nothing. Count it from the transcripts instead: a chat ran a workflow when it read that workflow's
# file, invoked its skill, or dispatched workflow-runner with its path. One chat counts once per workflow.
seen_in_chat = collections.Counter(); chat_last = {}
_proj = os.path.join(os.path.expanduser('~'), '.claude', 'projects', '-' + root.strip(os.sep).replace(os.sep, '-'))
# Evidence per workflow from routes.json: the scripts it runs and the files it writes. A chat ran a workflow when it
# read the workflow's file, invoked its skill, dispatched the runner with its path, or matched its evidence. So a run
# counts however the PM asked for it. Headless chats (scheduled jobs) are left to the run log.
_evidence = {}
for _c, _ws in _clusters.items():
    for _w, _e in _ws.items():
        pats = [re.compile(p) for p in (_e.get('evidence') or [])]
        _evidence[f"{_c}:{_w}"] = pats
for path in glob.glob(os.path.join(_proj, '*.jsonl')):
    hit, when, interactive, kit_edits, strong = set(), '', False, False, set()
    try:
        for line in open(path, encoding='utf-8', errors='replace'):
            if '"tool_use"' not in line and ('"entrypoint"' not in line or interactive):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not interactive and ev.get('type') == 'user' and ev.get('entrypoint') in ('claude-vscode', 'cli'):
                interactive = True
            for b in ((ev.get('message') or {}).get('content') or []):
                if not (isinstance(b, dict) and b.get('type') == 'tool_use'):
                    continue
                i = b.get('input') or {}
                text = ' '.join(str(i.get(k, '')) for k in ('file_path', 'skill', 'prompt', 'command'))
                found = set()
                # Reading a workflow file counts only through the Read tool; a chat that edits or greps workflow files
                # is maintaining the kit, not running the workflow.
                read_target = str(i.get('file_path', '')) if b.get('name') == 'Read' else ''
                runner = str(i.get('prompt', '')) if b.get('name') in ('Agent', 'Task') and i.get('subagent_type') == 'workflow-runner' else ''
                for w, full in _short.items():
                    if read_target.endswith(f"workflows/{w}.md") or f"workflows/{w}.md" in runner or i.get('skill') == w:
                        found.add(full)
                # Evidence is a file the chat wrote, or a script the chat ran as its command. A Bash command that only
                # mentions a path (grep, a heredoc that edits the kit) is not the workflow's work.
                target = ''
                if b.get('name') in ('Write', 'Edit'):
                    target = str(i.get('file_path', ''))
                elif b.get('name') == 'Bash':
                    cmd = str(i.get('command', '')).strip()
                    first = re.sub(r'^(cd [^;&]+[;&]+\s*)+', '', cmd).split('\n')[0]
                    if re.match(r'(python3?|bash|sh)\s+(-I\s+)?scripts/\S+\.(py|sh)\b', first):
                        target = first.split('|')[0][:300]
                if target:
                    for full, pats in _evidence.items():
                        if any(p.search(target) for p in pats):
                            found.add(full)
                            if target.startswith(('/', 'outputs', 'drafts', 'state')) and b.get('name') in ('Write', 'Edit') \
                                    and '/outputs/' in '/' + target.lstrip('/') or target.startswith('outputs/'):
                                strong.add(full)  # writing the workflow's own output is a run, even in a kit chat
                if i.get('skill') in ('todo', 'quick-close'):
                    found.add(i['skill'])
                if b.get('name') in ('Write', 'Edit') and re.search(r'/\.claude/(workflows|hooks|agents)/|/scripts/[^/]+\.py$', str(i.get('file_path', ''))):
                    kit_edits = True
                if runner or i.get('skill'):
                    strong |= found
                if found:
                    hit |= found; when = max(when, ev.get('timestamp', ''))
    except OSError:
        continue
    if not interactive:
        continue
    if kit_edits:
        hit = {w for w in hit if w in strong}  # a kit-maintenance chat counts only runs it actually dispatched or invoked
    for w in hit:
        seen_in_chat[w] += 1; chat_last[w] = max(chat_last.get(w, ''), when)

# Outputs a run left behind, for workflows whose files follow a known name. This catches runs older than the
# transcripts, which Claude Code deletes after 30 days.
OUTPUT_GLOBS = {
    'discover:competitive-scan': ['state/competitive/*.md', 'outputs/monthly/competitive-log.md'],
    'report:okr-refresh': ['outputs/monthly/*okr-report*.md', 'outputs/*/*okr-refresh*.md'],
    'report:strategy-refresh': ['outputs/strategy/*strategy*.md', 'outputs/strategy/*/*.md'],
    'sync:jira-reconcile': ['outputs/*/*jira-reconcile*.md'],
    'build:launch-package': ['outputs/launches/*/*.md'],
    'build:experiment-package': ['outputs/experiments/*/experiment-plan.md'],
    'report:workbench-health': ['outputs/monthly/*workbench-health*.md'],
    'discover:explore-brief': ['drafts/*-product-brief.md'],
    'build:prd-package': ['outputs/prds/*/prd.md'],
    'report:weekly-update': ['outputs/weekly/*weekly-update*.md', 'outputs/weekly/*status*.md'],
    'report:roadmap-build': ['outputs/roadmap-grooming/*/PLAN*.md'],
}
seen_in_outputs = collections.Counter(); out_last = {}
for w, patterns in OUTPUT_GLOBS.items():
    files = {p for pat in patterns for p in glob.glob(pat) if '-number-ledger' not in p and '.digest.' not in p}
    if files:
        seen_in_outputs[w] = len(files)
        out_last[w] = datetime.datetime.fromtimestamp(max(os.path.getmtime(p) for p in files)).isoformat(timespec='minutes')

print("# Workbench health —", now.strftime('%Y-%m-%d'))
print(f"\n## Runs logged: {sum(runs.values())}  (since {min(last.values()) if last else 'n/a'})")
print("\nThree sources, each counted separately: the run log (typed commands and scheduled jobs), chats that did the "
      "workflow's work however it was asked (its file, skill, scripts or outputs, from Claude Code transcripts kept 30 "
      "days), and output files the workflow writes. A workflow is used if any of the three is above zero.")
print("A dash under output files means the workflow saves no file of its own (meeting prep answers in chat), so a "
      "run older than the transcripts cannot be seen. Claude Code transcripts on this machine go back to "
      + (min((datetime.datetime.fromtimestamp(os.path.getmtime(p)) for p in glob.glob(os.path.join(_proj, '*.jsonl'))),
             default=now).strftime('%Y-%m-%d')) + ".")
print("\n| workflow | run log | chats that ran it | output files | last seen |")
print("|---|---|---|---|---|")
for c in cmds:
    stamps = [x for x in (last.get(c, ''), chat_last.get(c, ''), out_last.get(c, '')) if x]
    print(f"| /{c} | {runs.get(c, 0)} | {seen_in_chat.get(c, 0)} | {seen_in_outputs.get(c, 0) if c in OUTPUT_GLOBS else '—'} | "
          f"{max(stamps)[:16] if stamps else 'never'} |")
extra = [w for w in runs if w not in cmds and not w.endswith(':unspecified')]
unspecified = [w for w in runs if w.endswith(':unspecified')]
if unspecified: print("\nCluster runs logged without a workflow name (the router did not write its marker):", ", ".join(unspecified))
if extra: print("\nLogged names that match no command (renamed? typo?):", ", ".join(extra))
never = [c for c in cmds if not (runs.get(c) or seen_in_chat.get(c) or seen_in_outputs.get(c))]
print(f"\n## Never run ({len(never)}): " + ", ".join('/' + c for c in never))
print(f"\n## Blocked scheduled runs: {len(blocked)}")
for r in blocked[-10:]: print(" -", r.get('timestamp', '')[:16], r.get('workflow'), '—', r.get('note', ''))
print(f"\n## Failed runs: {len(failed)}")
for r in failed[-10:]: print(" -", r.get('timestamp', '')[:16], r.get('workflow'), '—', r.get('note', ''))
# Installed LaunchAgents: last successful run, stale when a weekday job has no success in 72h or a weekly/monthly
# job is more than a day past its own slot. A schedule that silently stopped is the same as no schedule.
import plistlib
agents_dir = os.environ.get('PM_LAUNCH_AGENTS_DIR') or os.path.expanduser('~/Library/LaunchAgents')
jobs = {}
for path in sorted(glob.glob(os.path.join(agents_dir, 'com.pm-workbench.*.plist'))):
    task = os.path.basename(path)[len('com.pm-workbench.'):-len('.plist')]
    try:
        with open(path, 'rb') as fh: cal = plistlib.load(fh).get('StartCalendarInterval')
    except Exception:
        cal = None
    cal = cal if isinstance(cal, list) else [cal] if isinstance(cal, dict) else []
    if not cal: continue  # file-watch agents (clip-watcher) do not log to scheduled-runs.csv
    days = {c.get('Weekday') for c in cal if 'Weekday' in c}
    jobs[task] = (31 + 1) * 24 if any('Day' in c for c in cal) else (7 + 1) * 24 if len(days) == 1 else 72
last_ok = {}
if os.path.exists('logs/scheduled-runs.csv'):
    for r in csv.DictReader(open('logs/scheduled-runs.csv', encoding='utf-8', errors='replace')):
        if r.get('status') in ('ok', 'skipped-nothing-new'):
            try: last_ok[r.get('task')] = datetime.datetime.fromisoformat(f"{r['date']}T{r['time']}")
            except (KeyError, ValueError): pass
stale = [t for t, hours in jobs.items() if t not in last_ok or (now - last_ok[t]).total_seconds() > hours * 3600]
print(f"\n## Scheduled jobs: {len(jobs)} installed, {len(stale)} stale")
for t in jobs:
    when = last_ok[t].strftime('%Y-%m-%d %H:%M') if t in last_ok else 'never'
    print(f" - {t}: last success {when}" + ("  **STALE**" if t in stale else ""))

print("\n## Registers")
for p in sorted(glob.glob('registers/*.csv')):
    n = max(0, sum(1 for l in open(p, encoding='utf-8', errors='replace') if l.strip()) - 1)
    print(f" - {p}: {n} rows, {os.path.getsize(p)//1024} KB")
inbox = [p for p in glob.glob('inbox/**/*', recursive=True) if os.path.isfile(p)]
old = [p for p in inbox if (now - datetime.datetime.fromtimestamp(os.path.getmtime(p))).days > 3]
print(f"\n## Inbox: {len(inbox)} unprocessed file(s), {len(old)} older than 3 days")
for p in old[:10]: print(" -", p)
stubs = [s for s in ('scripts/log_metrics.py', 'scripts/extract_document.sh', 'scripts/render_template.py') if os.path.exists(s) and 'is a stub' in open(s, errors='replace').read()]
print(f"\n## Stub scripts still unimplemented: {', '.join(stubs) or 'none'}")
br = [l for l in open('CLAUDE.md', encoding='utf-8', errors='replace').read().splitlines()[:30] if re.search(r'\[[A-Z][A-Z /~-]{3,}\]', l)]
print(f"\n## CLAUDE.md brackets still unfilled: {len(br)}")
for l in br[:6]: print("  ", l.strip()[:110])
if os.path.exists('BACKLOG.md'):
    items = [l.strip() for l in open('BACKLOG.md', encoding='utf-8') if l.strip().startswith('- [ ]')]
    print(f"\n## BACKLOG open items: {len(items)}")
    for l in items[:8]: print("  ", l[:110])

# Plan C: the same counts the monthly review uses, without recording a snapshot.
try:
    import sys as _sys
    _sys.path.insert(0, os.path.join(root, 'scripts'))
    import workbench_metrics as _wm
    print("\n## Metrics (read-only; run `/report monthly-review` to record a snapshot)")
    _m = _wm.compute(datetime.date.today())
    for _key, _grp, _label, _dir in _wm.METRICS[:10]:
        print(f" - {_label}: {'n/a' if _m[_key] is None else _m[_key]}")
except Exception as _e:
    print(f"\n## Metrics unavailable: {_e}")

# Weekly job only (run_scheduled.py workbench-health passes --rotate-if-needed): archive old, finished register rows
# when a register passes a size or age threshold. A manual run of this report never writes.
import sys as _argv
if '--rotate-if-needed' in _argv.argv[1:]:
    try:
        _argv.path.insert(0, os.path.join(root, 'scripts'))
        import rotate_registers as _rr
        _today = datetime.date.today()
        _moved = _rr.rotate(_rr.Path(root), 6, _today, auto=True)
        print("\n## Register rotation")
        if not any(_r['moved'] for _r in _moved):
            print(" - Nothing moved: no register has enough old, finished rows to pass its threshold.")
        for _r in _moved:
            if _r['moved']:
                print(f" - {_r['register']}: moved {_r['moved']} of {_r['eligible']} old, finished rows to archive/registers/")
        _note = _rr.write_note(_rr.Path(root), _moved, 6, _today)
        if _note:
            print(f"wrote {_note}")
    except Exception as _e:
        print(f"\n## Register rotation failed: {_e}")

    # First weekly run of a month: score the logged kit changes (before/after windows). It replaces the separate
    # monthly-review job's kit-change question; the monthly-review workflow stays for a person to ask for by name.
    try:
        import glob as _glob
        _month = _today.strftime('%Y-%m')
        _ledger = os.path.join(root, 'state', 'kit-changes.csv')
        if os.path.isfile(_ledger) and not _glob.glob(os.path.join(root, 'outputs', 'monthly', f'{_month}-*-kit-change-impact.md')):
            import kit_change_impact as _kci
            _text_args = ['report', '--root', root]
            print("\n## Kit change impact (first run this month)")
            _kci.main(_text_args)
    except Exception as _e:
        print(f"\n## Kit change impact failed: {_e}")
