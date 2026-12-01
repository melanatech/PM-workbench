#!/usr/bin/env python3
"""API spike: stub an integration from its contract and say what was, and was not, proven.

Stdlib only. One spike lives in one folder (outputs/spikes/<slug>/):

    contract.json     the integration as best the PM can document it; every endpoint says
                      where its shape came from (`documented` with a ref, or `assumed`)
    scenarios.json    the product flow, plus the failure states a sprint would have to handle
    evidence/         what actually ran (verify.json, probe-*.json); each file carries the
                      contract hash, so evidence for an older contract never counts

Commands:
    init     --spike-dir DIR --api NAME        scaffold contract.json and scenarios.json
    serve    --spike-dir DIR [--port 8787]     run the stub on 127.0.0.1 for a prototype
    verify   --spike-dir DIR                   run scenarios against the stub, write evidence
    probe    --spike-dir DIR --endpoint ID ... one approved call to a sandbox, shape-only evidence
    verdict  --spike-dir DIR [--json]          the only place a feasibility claim is allowed

Evidence levels, per endpoint:
    0 assumed            the shape is a guess
    1 documented         the shape came from code or docs; nothing has run
    2 stub-verified      the flow passes against a stub built from a documented contract
    3 sandbox-confirmed  a real call returned the contract's status and shape

A stub proves the product flow works against the contract's shape. It cannot prove the API
behaves that way, so a stub built from an assumed contract stays at level 0 (that would be
circular), and the verdict never says "feasible" below level 3 on every critical endpoint.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LEVEL_NAMES = {0: "assumed", 1: "documented", 2: "stub-verified", 3: "sandbox-confirmed"}

VERDICT_WORDS = {
    0: "Not established. The contract is still assumed, so nothing here says the integration exists in this shape.",
    1: "Documented, not exercised. The contract comes from code or docs, but nothing has run against it.",
    2: ("Consistent with the contract, from a stub only. The product flow works against the contract's "
        "shape. The real API has not been called, so this does not show the API behaves that way."),
    3: ("Confirmed in the sandbox for every critical endpoint: status and shape matched. This is not a "
        "load, quota, auth-at-scale, or production claim, and the engineering lead still owns the "
        "feasibility call."),
}

CONTRACT_TEMPLATE = {
    "api": "",
    "base_url_sandbox": "",
    "auth": {"kind": "bearer", "env_var": "SPIKE_API_TOKEN", "header": "", "source": {"kind": "assumed", "ref": ""}},
    "endpoints": [
        {
            "id": "get-thing",
            "method": "GET",
            "path": "/things/{id}",
            "critical": True,
            "needed_for": "what the product flow uses this call for",
            "source": {"kind": "assumed", "ref": "path, URL, or repo@commit:file where this shape was read"},
            "request": {"schema": {}},
            "response": {
                "status": 200,
                "schema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}},
                "example": {"id": "example-id"},
            },
            "errors": [
                {"status": 401, "body": {"error": "unauthorized"}},
                {"status": 404, "body": {"error": "not_found"}},
                {"status": 429, "body": {"error": "rate_limited"}},
            ],
        }
    ],
}

SCENARIOS_TEMPLATE = {
    "scenarios": [
        {
            "name": "happy path",
            "steps": [
                {"endpoint": "get-thing", "path_params": {"id": "example-id"}, "expect_status": 200,
                 "expect_fields": ["id"]}
            ],
        },
        {
            "name": "rate limited",
            "steps": [
                {"endpoint": "get-thing", "path_params": {"id": "example-id"}, "inject": 429,
                 "expect_status": 429}
            ],
        },
    ]
}


# ---------------------------------------------------------------- schema check (JSON-schema-lite)

_TYPES = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def validate(schema, value, path="$"):
    """Return a list of problems. Understands type, required, properties, items, enum."""
    if not schema:
        return []
    problems = []
    want = schema.get("type")
    if want is not None:
        wants = want if isinstance(want, list) else [want]
        if not any(_TYPES.get(t, lambda v: False)(value) for t in wants):
            return ["%s: expected %s, got %s" % (path, "/".join(wants), type_name(value))]
    if "enum" in schema and value not in schema["enum"]:
        problems.append("%s: %r not in enum" % (path, value))
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append("%s: missing required field '%s'" % (path, key))
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                problems.extend(validate(sub, value[key], "%s.%s" % (path, key)))
    if isinstance(value, list) and schema.get("items"):
        for i, item in enumerate(value[:20]):
            problems.extend(validate(schema["items"], item, "%s[%d]" % (path, i)))
    return problems


def type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def shape_of(value, depth=0):
    """A value-free picture of a response: key names and types only, so no real data is stored."""
    if isinstance(value, dict):
        if depth >= 4:
            return "object"
        return {k: shape_of(v, depth + 1) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape_of(value[0], depth + 1)] if value else []
    return type_name(value)


# ---------------------------------------------------------------- files

def contract_path(spike):
    return Path(spike) / "contract.json"


def load_contract(spike):
    path = contract_path(spike)
    if not path.is_file():
        raise SystemExit("no contract.json in %s (run init first)" % spike)
    return json.loads(path.read_text(encoding="utf-8"))


def contract_sha(spike):
    return hashlib.sha256(contract_path(spike).read_bytes()).hexdigest()[:16]


def endpoint_by_id(contract, endpoint_id):
    for ep in contract.get("endpoints", []):
        if ep.get("id") == endpoint_id:
            return ep
    raise SystemExit("no endpoint '%s' in contract.json" % endpoint_id)


def source_kind(item):
    src = (item or {}).get("source") or {}
    if src.get("kind") == "documented" and (src.get("ref") or "").strip():
        return "documented"
    return "assumed"


def self_check(contract):
    """Problems in the contract itself, before anything runs."""
    problems = []
    seen = set()
    if not contract.get("endpoints"):
        problems.append("contract has no endpoints")
    for ep in contract.get("endpoints", []):
        eid = ep.get("id") or "(no id)"
        if eid in seen:
            problems.append("%s: duplicate endpoint id" % eid)
        seen.add(eid)
        for field in ("method", "path"):
            if not ep.get(field):
                problems.append("%s: missing %s" % (eid, field))
        resp = ep.get("response") or {}
        if "example" not in resp:
            problems.append("%s: response has no example for the stub to serve" % eid)
        else:
            for p in validate(resp.get("schema"), resp.get("example")):
                problems.append("%s: example breaks its own response schema (%s)" % (eid, p))
    return problems


# ---------------------------------------------------------------- the stub

def _compile_path(template):
    parts = re.split(r"(\{[^}/]+\})", template)
    rx = "".join("([^/]+)" if p.startswith("{") else re.escape(p) for p in parts)
    return re.compile("^" + rx + "$")


def make_handler(contract):
    routes = [(ep["method"].upper(), _compile_path(ep["path"]), ep) for ep in contract.get("endpoints", [])]
    auth = contract.get("auth") or {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test and CLI output quiet
            pass

        def _send(self, status, body):
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Stub", "api-spike")
            self.end_headers()
            self.wfile.write(data)

        def _handle(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            path = urllib.parse.urlparse(self.path).path
            endpoint = None
            for method, rx, ep in routes:
                if method == self.command and rx.match(path):
                    endpoint = ep
                    break
            if endpoint is None:
                return self._send(404, {"error": "stub_no_such_endpoint", "path": path})
            kind = auth.get("kind", "none")
            if kind == "bearer" and not (self.headers.get("Authorization") or "").startswith("Bearer "):
                return self._send(401, {"error": "stub_missing_bearer_token"})
            if kind == "header" and not self.headers.get(auth.get("header") or "X-Api-Key"):
                return self._send(401, {"error": "stub_missing_auth_header"})
            inject = self.headers.get("X-Stub-Inject")
            if inject:
                try:
                    status = int(inject)
                except ValueError:
                    status = 500
                for err in endpoint.get("errors", []):
                    if err.get("status") == status:
                        return self._send(status, err.get("body", {}))
                return self._send(status, {"error": "stub_injected_%d" % status})
            schema = (endpoint.get("request") or {}).get("schema")
            if schema:
                try:
                    body = json.loads(raw.decode("utf-8") or "null")
                except ValueError:
                    return self._send(400, {"error": "stub_request_not_json"})
                problems = validate(schema, body)
                if problems:
                    return self._send(400, {"error": "stub_request_invalid", "details": problems})
            resp = endpoint.get("response") or {}
            return self._send(int(resp.get("status", 200)), resp.get("example", {}))

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

    return Handler


def start_stub(contract, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(contract))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------- verify

def _call(base, ep, step, token):
    path = ep["path"]
    for key, val in (step.get("path_params") or {}).items():
        path = path.replace("{%s}" % key, urllib.parse.quote(str(val), safe=""))
    data = None
    headers = dict(step.get("headers") or {})
    if step.get("body") is not None:
        data = json.dumps(step["body"]).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    if token:
        headers.setdefault("Authorization", "Bearer " + token)
    if step.get("inject"):
        headers["X-Stub-Inject"] = str(step["inject"])
    req = urllib.request.Request(base + path, data=data, method=ep["method"].upper(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, body
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8")


def run_verify(spike):
    contract = load_contract(spike)
    spath = Path(spike) / "scenarios.json"
    if not spath.is_file():
        raise SystemExit("no scenarios.json in %s (run init first)" % spike)
    scenarios = json.loads(spath.read_text(encoding="utf-8")).get("scenarios", [])
    problems = self_check(contract)
    results = []
    success_ok, failed = {}, set()
    server = start_stub(contract)
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        for sc in scenarios:
            for i, step in enumerate(sc.get("steps", []), 1):
                eid = step.get("endpoint")
                try:
                    ep = endpoint_by_id(contract, eid)
                except SystemExit as exc:
                    results.append({"scenario": sc.get("name"), "step": i, "endpoint": eid, "ok": False,
                                    "detail": str(exc)})
                    continue
                status, raw = _call(base, ep, step, "stub-token")
                detail, ok = [], True
                expect = step.get("expect_status", (ep.get("response") or {}).get("status", 200))
                if status != expect:
                    ok = False
                    detail.append("expected status %s, got %s" % (expect, status))
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body, ok = None, False
                    detail.append("response was not JSON")
                if isinstance(body, dict):
                    for field in step.get("expect_fields", []):
                        if field not in body:
                            ok = False
                            detail.append("missing field '%s'" % field)
                if status == (ep.get("response") or {}).get("status", 200) and not step.get("inject"):
                    for p in validate((ep.get("response") or {}).get("schema"), body):
                        ok = False
                        detail.append(p)
                    if ok:
                        success_ok.setdefault(eid, 0)
                        success_ok[eid] += 1
                if not ok:
                    failed.add(eid)
                results.append({"scenario": sc.get("name"), "step": i, "endpoint": eid, "ok": ok,
                                "detail": "; ".join(detail) or "ok"})
    finally:
        server.shutdown()
        server.server_close()
    passed = sorted(e for e in success_ok if e not in failed)
    covered = {r["endpoint"] for r in results}
    evidence = {
        "kind": "verify",
        "date": date.today().isoformat(),
        "contract_sha": contract_sha(spike),
        "contract_problems": problems,
        "results": results,
        "endpoints_passed": [] if problems else passed,
        "endpoints_failed": sorted(failed),
        "endpoints_not_covered": sorted(ep["id"] for ep in contract.get("endpoints", []) if ep["id"] not in covered),
    }
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    (out / "verify.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


# ---------------------------------------------------------------- probe (one approved sandbox call)

PROD_HOST = re.compile(r"(^|[.-])(prod|production|live)([.-]|$)", re.I)


def run_probe(spike, endpoint_id, base_url, token_env, path_params, body, allow_write, not_production):
    contract = load_contract(spike)
    ep = endpoint_by_id(contract, endpoint_id)
    base_url = (base_url or contract.get("base_url_sandbox") or "").rstrip("/")
    if not base_url:
        raise SystemExit("no sandbox base URL: set base_url_sandbox in contract.json or pass --base-url")
    parsed = urllib.parse.urlparse(base_url)
    local = parsed.hostname in ("localhost", "127.0.0.1")
    if parsed.scheme != "https" and not local:
        raise SystemExit("refusing %s: probes use https (http only for localhost)" % base_url)
    if PROD_HOST.search(parsed.hostname or "") and not not_production:
        raise SystemExit("refusing %s: the host looks like production. This workflow never calls "
                         "production. If it is a sandbox, pass --not-production after checking." % parsed.hostname)
    method = ep["method"].upper()
    if method not in ("GET", "HEAD") and not allow_write:
        raise SystemExit("%s is not read-only: pass --allow-write only after the PM approved this exact call" % method)
    auth = contract.get("auth") or {}
    env_name = token_env or auth.get("env_var") or ""
    token = os.environ.get(env_name, "") if env_name else ""
    if auth.get("kind", "none") != "none" and not token:
        raise SystemExit("credential not found: set the %s environment variable (it is never written to a file)"
                         % (env_name or "<unset>"))
    step = {"path_params": path_params, "body": body}
    path = ep["path"]
    for key, val in path_params.items():
        path = path.replace("{%s}" % key, urllib.parse.quote(str(val), safe=""))
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        if auth.get("kind") == "header":
            headers[auth.get("header") or "X-Api-Key"] = token
        else:
            headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base_url + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status, raw, header_names = resp.status, resp.read().decode("utf-8", "replace"), sorted(resp.headers.keys())
    except urllib.error.HTTPError as err:
        status, raw, header_names = err.code, err.read().decode("utf-8", "replace"), sorted(err.headers.keys())
    try:
        parsed_body = json.loads(raw) if raw else None
        json_ok = True
    except ValueError:
        parsed_body, json_ok = None, False
    expected = (ep.get("response") or {}).get("status", 200)
    problems = validate((ep.get("response") or {}).get("schema"), parsed_body) if json_ok else ["response was not JSON"]
    evidence = {
        "kind": "probe",
        "date": date.today().isoformat(),
        "contract_sha": contract_sha(spike),
        "endpoint": endpoint_id,
        "method": method,
        "host": parsed.hostname,
        "expected_status": expected,
        "observed_status": status,
        "response_header_names": header_names,
        "response_shape": shape_of(parsed_body) if json_ok else "not-json",
        "shape_problems": problems,
        "ok": status == expected and not problems,
    }
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    n = len(list(out.glob("probe-%s-*.json" % endpoint_id))) + 1
    (out / ("probe-%s-%d.json" % (endpoint_id, n))).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


# ---------------------------------------------------------------- verdict

def load_evidence(spike):
    sha = contract_sha(spike)
    verify, probes, stale = None, [], []
    folder = Path(spike) / "evidence"
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            if path.name == "verdict.json":
                continue
            try:
                ev = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if ev.get("contract_sha") != sha:
                stale.append(path.name)
                continue
            if ev.get("kind") == "verify":
                verify = ev
            elif ev.get("kind") == "probe":
                probes.append(ev)
    return verify, probes, stale


def compute_levels(spike):
    contract = load_contract(spike)
    verify, probes, stale = load_evidence(spike)
    confirmed = {p["endpoint"] for p in probes if p.get("ok")}
    passed = set((verify or {}).get("endpoints_passed", []))
    rows = []
    for ep in contract.get("endpoints", []):
        level = 1 if source_kind(ep) == "documented" else 0
        notes = []
        if ep["id"] in passed:
            if level >= 1:
                level = 2
            else:
                notes.append("stub passed, but the contract shape is assumed, so that proves nothing")
        elif verify and ep["id"] in verify.get("endpoints_not_covered", []):
            notes.append("no scenario covers it")
        elif verify and ep["id"] in verify.get("endpoints_failed", []):
            notes.append("stub run failed")
        if ep["id"] in confirmed:
            level = 3
        elif any(p["endpoint"] == ep["id"] and not p.get("ok") for p in probes):
            notes.append("a sandbox call did not match the contract")
        rows.append({"id": ep["id"], "method": ep.get("method", ""), "path": ep.get("path", ""),
                     "critical": bool(ep.get("critical", True)), "needed_for": ep.get("needed_for", ""),
                     "level": level, "level_name": LEVEL_NAMES[level], "notes": notes})
    return contract, rows, verify, probes, stale


def build_verdict(spike):
    contract, rows, verify, probes, stale = compute_levels(spike)
    problems = self_check(contract)
    critical = [r for r in rows if r["critical"]] or rows
    floor = min((r["level"] for r in critical), default=0)
    if problems:
        floor = 0
    probe_statuses = sorted({(p["endpoint"], p["observed_status"]) for p in probes})
    unverified = []
    if source_kind({"source": (contract.get("auth") or {}).get("source")}) != "documented":
        unverified.append("authentication is assumed, not documented")
    for r in rows:
        if r["level"] < 3:
            unverified.append("%s %s: %s" % (r["method"], r["path"], r["level_name"]))
    if verify:
        for e in contract.get("endpoints", []):
            for err in e.get("errors", []):
                seen = any(p["endpoint"] == e["id"] and p["observed_status"] == err.get("status") for p in probes)
                if not seen:
                    unverified.append("%s: %s response seen only on the stub" % (e["id"], err.get("status")))
    verdict = {
        "api": contract.get("api", ""),
        "date": date.today().isoformat(),
        "contract_sha": contract_sha(spike),
        "level": floor,
        "level_name": LEVEL_NAMES[floor],
        "words": VERDICT_WORDS[floor],
        "endpoints": rows,
        "contract_problems": problems,
        "stale_evidence": stale,
        "unverified": unverified,
        "sandbox_statuses_seen": ["%s:%s" % s for s in probe_statuses],
    }
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    return verdict


def render_verdict(v):
    lines = ["**Evidence level: %d of 3, %s**" % (v["level"], v["level_name"]), "", v["words"], ""]
    lines += ["| Endpoint | Critical | Level | Notes |", "|---|---|---|---|"]
    for r in v["endpoints"]:
        lines.append("| %s %s | %s | %d %s | %s |" % (r["method"], r["path"], "yes" if r["critical"] else "no",
                                                       r["level"], r["level_name"], "; ".join(r["notes"]) or ""))
    if v["contract_problems"]:
        lines += ["", "Contract problems (fix before trusting any level):"] + ["- " + p for p in v["contract_problems"]]
    if v["stale_evidence"]:
        lines += ["", "Ignored, because the contract changed after it ran: " + ", ".join(v["stale_evidence"])]
    if v["unverified"]:
        lines += ["", "Not proven:"] + ["- " + u for u in v["unverified"]]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--spike-dir", required=True)
    p.add_argument("--api", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--spike-dir", required=True)
    p.add_argument("--port", type=int, default=8787)
    p = sub.add_parser("verify")
    p.add_argument("--spike-dir", required=True)
    p = sub.add_parser("probe")
    p.add_argument("--spike-dir", required=True)
    p.add_argument("--endpoint", required=True)
    p.add_argument("--base-url", default="")
    p.add_argument("--token-env", default="")
    p.add_argument("--path-param", action="append", default=[], help="key=value, repeatable")
    p.add_argument("--body-file", default="")
    p.add_argument("--allow-write", action="store_true")
    p.add_argument("--not-production", action="store_true")
    p = sub.add_parser("verdict")
    p.add_argument("--spike-dir", required=True)
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "init":
        spike = Path(args.spike_dir)
        if contract_path(spike).exists():
            raise SystemExit("%s already has a contract.json; edit it in place" % spike)
        spike.mkdir(parents=True, exist_ok=True)
        contract = json.loads(json.dumps(CONTRACT_TEMPLATE))
        contract["api"] = args.api
        contract_path(spike).write_text(json.dumps(contract, indent=2) + "\n", encoding="utf-8")
        (spike / "scenarios.json").write_text(json.dumps(SCENARIOS_TEMPLATE, indent=2) + "\n", encoding="utf-8")
        print("created %s and scenarios.json" % contract_path(spike))
        return 0
    if args.cmd == "serve":
        contract = load_contract(args.spike_dir)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(contract))
        print("stub for %s on http://127.0.0.1:%d (Ctrl-C to stop; header X-Stub-Inject: <status> forces an error)"
              % (contract.get("api", "api"), server.server_address[1]))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if args.cmd == "verify":
        ev = run_verify(args.spike_dir)
        bad = [r for r in ev["results"] if not r["ok"]]
        print("verify: %d steps, %d failed; contract problems: %d" % (len(ev["results"]), len(bad), len(ev["contract_problems"])))
        for r in bad:
            print("  FAIL %s #%s %s: %s" % (r["scenario"], r["step"], r["endpoint"], r["detail"]))
        for pr in ev["contract_problems"]:
            print("  CONTRACT %s" % pr)
        return 1 if bad or ev["contract_problems"] else 0
    if args.cmd == "probe":
        params = {}
        for item in args.path_param:
            key, _, val = item.partition("=")
            params[key] = val
        body = json.loads(Path(args.body_file).read_text(encoding="utf-8")) if args.body_file else None
        ev = run_probe(args.spike_dir, args.endpoint, args.base_url, args.token_env, params, body,
                       args.allow_write, args.not_production)
        print("probe %s: expected %s, observed %s, shape problems: %d -> %s" % (
            ev["endpoint"], ev["expected_status"], ev["observed_status"], len(ev["shape_problems"]),
            "MATCH" if ev["ok"] else "NO MATCH"))
        return 0 if ev["ok"] else 1
    if args.cmd == "verdict":
        v = build_verdict(args.spike_dir)
        print(json.dumps(v, indent=2) if args.json else render_verdict(v))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
