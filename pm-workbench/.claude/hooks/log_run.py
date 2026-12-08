#!/usr/bin/env python3
"""Stop hook: append one line to logs/run-log.csv for the turn that just ended,
IF that turn invoked a workbench command. Enforces CLAUDE.md rule 19 without
relying on the model remembering to do it.

Reads the session transcript (JSONL) that Claude Code passes in, finds the last
user message, and records the /command it started with. Plain-language turns
that routed to a command are logged as 'chat' unless the transcript shows a
Skill invocation.
"""
import sys, os, json, csv, datetime, re
sys.path.insert(0, os.path.dirname(__file__))
from _common import payload, root, warn

try:
    p = payload()
    if p.get('stop_hook_active'):
        sys.exit(0)
    tp = p.get('transcript_path')
    if not tp or not os.path.exists(tp):
        sys.exit(0)
    cmd, last_user_ts, blocked, first_arg, runner_workflow = None, None, False, '', None
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'workflows', 'routes.json'), encoding='utf-8') as _rf:
            _by_name = {w: f"{c}:{w}" for c, ws in json.load(_rf).get('clusters', {}).items() for w in ws}
    except Exception:
        _by_name = {}
    with open(tp, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            try: ev = json.loads(line)
            except Exception: continue
            msg = ev.get('message') or {}
            role = msg.get('role') or ev.get('type') or ev.get('role')
            content = msg.get('content')
            if isinstance(content, list):
                texts = [c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text']
                skills = [c.get('input', {}).get('skill') or c.get('input', {}).get('command') for c in content if isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('name') in ('Skill',)]
                text = "\n".join(texts)
            else:
                text, skills = (content or ''), []
            if role == 'user':
                uq = re.search(r'<user_query>\s*(.*?)\s*</user_query>', text, re.S)
                if uq:
                    text = uq.group(1)
            if role == 'user' and text.strip() and not text.startswith('<'):
                cmd = None; blocked = False; first_arg = ''; runner_workflow = None
                last_user_ts = ev.get('timestamp')
                first = text.strip().split()[0] if text.strip() else ''
                if first.startswith('/'):
                    cmd = first.lstrip('/').split(':')[-1]
                    rest = text.strip().split()
                    first_arg = rest[1] if len(rest) > 1 else ''
            elif role == 'assistant':
                for s_ in skills:
                    if s_: cmd = str(s_).lstrip('/')
                if isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get('type') == 'tool_use' and c.get('name') in ('Agent', 'Task'):
                            prompt = str((c.get('input') or {}).get('prompt') or '')
                            for w, full in _by_name.items():
                                if f"workflows/{w}.md" in prompt:
                                    runner_workflow = full
                if 'BLOCKED:' in text: blocked = True
    if not cmd and runner_workflow:
        cmd = runner_workflow  # a plain-language ask that dispatched workflow-runner on a workflow file
    if not cmd:
        sys.exit(0)  # ordinary chat turn — not a workflow run
    # Cluster commands (/build, /report, ...) log as cluster:workflow. The router writes
    # state/.run-workflow ("cluster:workflow") before it dispatches; a workflow name typed as
    # the first argument is the fallback. The marker is removed after use so it cannot go stale.
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'workflows', 'routes.json'), encoding='utf-8') as rf:
            clusters = json.load(rf).get('clusters', {})
    except Exception:
        clusters = {}
    if cmd in clusters:
        marker = os.path.join(root(), 'state', '.run-workflow')
        chosen = None
        try:
            if os.path.isfile(marker) and not os.path.islink(marker):
                got = open(marker, encoding='utf-8').read().strip()
                c, _, w = got.partition(':')
                fresh = True
                if last_user_ts:
                    try:
                        t0 = datetime.datetime.fromisoformat(last_user_ts.replace('Z', '+00:00')).timestamp()
                        fresh = os.path.getmtime(marker) >= t0 - 2
                    except Exception:
                        fresh = True
                if c == cmd and w in clusters[cmd] and fresh:
                    chosen = got
                os.unlink(marker)
        except Exception:
            pass
        if not chosen and first_arg and first_arg.lstrip('/') in clusters[cmd]:
            chosen = f"{cmd}:{first_arg.lstrip('/')}"
        cmd = chosen or f"{cmd}:unspecified"
    logp = os.path.join(root(), 'logs', 'run-log.csv')
    os.makedirs(os.path.dirname(logp), exist_ok=True)
    new = not os.path.exists(logp) or os.path.getsize(logp) == 0
    dur = ''
    if last_user_ts:
        try:
            t0 = datetime.datetime.fromisoformat(last_user_ts.replace('Z', '+00:00'))
            dur = str(round((datetime.datetime.now(datetime.timezone.utc) - t0).total_seconds() / 60, 1))
        except Exception:
            pass
    with open(logp, 'a', newline='', encoding='utf-8') as fh:
        w = csv.writer(fh, lineterminator='\n')
        if new: w.writerow(['timestamp', 'workflow', 'approx_duration_min', 'success', 'note'])
        w.writerow([datetime.datetime.now().isoformat(timespec='seconds'), cmd, dur, 'blocked' if blocked else 'ok', 'logged by hook'])
    sys.exit(0)
except SystemExit:
    raise
except Exception as e:
    warn(f"log_run skipped: {e}")
