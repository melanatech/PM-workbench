#!/usr/bin/env python3
"""API spike: stub an integration from its contract and say what was, and was not, proven.

Stdlib only. One spike lives in one folder (outputs/spikes/<slug>/):

    contract.json     the integration as best the PM can document it; every endpoint says
                      where its shape came from (`documented` with a ref, or `assumed`)
    scenarios.json    the product flow, plus the failure states a sprint would have to handle
    evidence/         what actually ran (verify.json, probe-*.json); each file carries the
                      contract hash (verify also the scenarios hash), so evidence for an
                      older version never counts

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
    3 sandbox-confirmed  a real sandbox call matched the contract, on an endpoint already at 2

A stub proves the product flow works against the contract's shape. It cannot prove the API
behaves that way, so a stub built from an assumed contract stays at level 0 (that would be
circular), a documented endpoint whose response shape is itself undocumented stays at 1, and
the verdict never says anything stronger than level 2 without a real, non-local sandbox call.
Level 3 is reached only through level 2, and only if the newest call to that endpoint matched.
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
    1: "Documented, not exercised. The contract comes from code or docs, but nothing has run against it, or the response shape is not documented well enough for a stub run to mean anything.",
    2: ("Consistent with the contract, from a stub only. The product flow works against the contract's "
        "shape. The real API has not been called, so this does not show the API behaves that way."),
    3: ("Confirmed in the sandbox for every critical endpoint: status and shape matched on the newest "
        "call. This is not a load, quota, auth-at-scale, or production claim, and the engineering "
        "lead still owns the feasibility call."),
}

CONTRACT_TEMPLATE = {
    "api": "",
    "base_url_sandbox": "",
    "auth": {"kind": "bearer", "env_var": "SPIKE_API_TOKEN", "header": "", "source": {"kind": "assumed", "ref": ""}},
    "required_headers": [],
    "needs": [],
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

INIT_GUIDE = """
Fill in contract.json:
  auth.kind            bearer | header | none  (header: also set auth.header; env_var names the variable holding the token)
  required_headers     other headers every call needs, e.g. [{"name": "x-store-id", "env_var": "SPIKE_STORE_ID"}]
  endpoints[].source   {"kind": "documented", "ref": "<path, URL, or repo@commit:file>"} or leave it assumed
  endpoints[].critical false for nice-to-haves, so they do not hold the verdict down
  response.schema      the fields the flow needs; an object with no properties, or an array with no items,
                       is too weak for a stub run to mean anything (the endpoint stays at level 1)
  response.source      optional; set it to assumed when the request is documented but the response rows are not
  needs                what the product needs from this API, one entry each: {id, for, text, met_by, gap, note}.
                       met_by is an endpoint id, an "endpoint/variant" id, or a list of them; leave it null and
                       write `gap` when nothing serves the need. The verdict lists every unmet need, so a contract
                       that models only what exists cannot look complete.
  response.variants    for one route whose rows depend on the request (a report-query endpoint): a list of
                       {id, when, schema, example, source}. `when` maps dotted request-body paths to a value
                       (a list value means "contains all"). The stub answers the matching variant and refuses a
                       request that matches none; a scenario step names the one it expects with `expect_variant`.
                       The endpoint reaches level 2 only when every variant has a passing step and real row fields.
  response.example     invented values only, never real customer or merchant data
Fill in scenarios.json: the product flow, each field it needs (expect_fields), and the failure states
(inject: 401/403/404/429/500...), then run `verify`.
"""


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


def validate(schema, value, path="$", redact=False):
    """Return a list of problems. Understands type, required, properties, items, enum.

    With redact=True a problem never contains a value from `value`, only type names and
    schema-declared names, so the result is safe to write to disk.
    """
    if not schema:
        return []
    problems = []
    want = schema.get("type")
    if want is not None:
        wants = want if isinstance(want, list) else [want]
        if not any(_TYPES.get(t, lambda v: False)(value) for t in wants):
            return ["%s: expected %s, got %s" % (path, "/".join(wants), type_name(value))]
    if "enum" in schema and value not in schema["enum"]:
        problems.append("%s: value not in enum" % path if redact else "%s: %r not in enum" % (path, value))
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append("%s: missing required field '%s'" % (path, key))
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                problems.extend(validate(sub, value[key], "%s.%s" % (path, key), redact))
    if isinstance(value, list) and schema.get("items"):
        for i, item in enumerate(value[:20]):
            problems.extend(validate(schema["items"], item, "%s[%d]" % (path, i), redact))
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


def shape_of(value, schema=None, depth=0):
    """A value-free picture of a response: types only. Dict keys are written only when the
    schema declares them; any other key collapses into a count, because a key can itself be
    data (a map keyed by email or id)."""
    if isinstance(value, dict):
        if depth >= 4:
            return "object"
        props = (schema or {}).get("properties") or {}
        out, extra = {}, 0
        for key in sorted(value):
            if key in props:
                out[key] = shape_of(value[key], props[key], depth + 1)
            else:
                extra += 1
        if extra:
            out["<undeclared keys>"] = extra
        return out
    if isinstance(value, list):
        item_schema = (schema or {}).get("items")
        return [shape_of(value[0], item_schema, depth + 1)] if value else []
    return type_name(value)


def weak_schema(schema):
    """True when the schema says too little for a shape check to mean anything.

    An object needs properties, an array needs items, and a required property that is itself
    weak makes the whole schema weak: a response whose `data` rows are open objects proves
    nothing about the rows."""
    if not schema:
        return True
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not props:
            return True
        return any(weak_schema(props.get(name)) for name in schema.get("required", []) if name in props)
    if kind == "array":
        items = schema.get("items")
        return not items or weak_schema(items)
    return kind is None


# ---------------------------------------------------------------- files

def contract_path(spike):
    return Path(spike) / "contract.json"


def load_contract(spike):
    path = contract_path(spike)
    if not path.is_file():
        raise SystemExit("no contract.json in %s (run init first)" % spike)
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path):
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else ""


def contract_sha(spike):
    return _sha(contract_path(spike))


def scenarios_sha(spike):
    return _sha(Path(spike) / "scenarios.json")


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


def response_documented(ep):
    resp = ep.get("response") or {}
    return source_kind(resp) == "documented" if "source" in resp else True


def variant_documented(ep, variant):
    """A variant is documented by its own source, else by the response's, else by the endpoint's."""
    if "source" in variant:
        return source_kind(variant) == "documented"
    return response_documented(ep)


def _dig(obj, dotted):
    for part in dotted.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            return None, False
    return obj, True


def variant_matches(when, body):
    """`when` maps dotted request-body paths to a value. A list value means the request's list
    must contain every item; anything else must be equal."""
    for path, want in (when or {}).items():
        got, found = _dig(body, path)
        if not found:
            return False
        if isinstance(want, list):
            if not isinstance(got, list) or any(item not in got for item in want):
                return False
        elif got != want:
            return False
    return True


def pick_variant(ep, body):
    """For a route whose rows depend on the request: the first response variant that matches."""
    for variant in (ep.get("response") or {}).get("variants") or []:
        if variant_matches(variant.get("when"), body):
            return variant
    return None


def self_check(contract):
    """Problems in the contract itself, before anything runs."""
    problems = []
    seen = set()
    if not contract.get("endpoints"):
        problems.append("contract has no endpoints")
    for rh in contract.get("required_headers", []):
        if not rh.get("name") or not rh.get("env_var"):
            problems.append("required_headers entries need a name and an env_var")
    for ep in contract.get("endpoints", []):
        eid = ep.get("id") or "(no id)"
        if eid in seen:
            problems.append("%s: duplicate endpoint id" % eid)
        seen.add(eid)
        for field in ("method", "path"):
            if not ep.get(field):
                problems.append("%s: missing %s" % (eid, field))
        resp = ep.get("response") or {}
        variants = resp.get("variants") or []
        if not variants and "example" not in resp:
            problems.append("%s: response has no example for the stub to serve" % eid)
        elif "example" in resp:
            for p in validate(resp.get("schema"), resp.get("example")):
                problems.append("%s: example breaks its own response schema (%s)" % (eid, p))
        vseen = set()
        for v in variants:
            vid = v.get("id") or ""
            if not vid:
                problems.append("%s: a response variant has no id" % eid)
            elif vid in vseen:
                problems.append("%s: duplicate variant id %s" % (eid, vid))
            vseen.add(vid)
            label = "%s/%s" % (eid, vid or "(no id)")
            if not v.get("when"):
                problems.append("%s: variant has no `when`, so it would match every request" % label)
            if "example" not in v:
                problems.append("%s: variant has no example" % label)
            else:
                for p in validate(v.get("schema") or resp.get("schema"), v["example"]):
                    problems.append("%s: variant example breaks its schema (%s)" % (label, p))
    refs = {ep.get("id") for ep in contract.get("endpoints", [])}
    for ep in contract.get("endpoints", []):
        for v in (ep.get("response") or {}).get("variants") or []:
            refs.add("%s/%s" % (ep.get("id"), v.get("id")))
    nseen = set()
    for need in contract.get("needs", []):
        nid = need.get("id") or "(no id)"
        if nid in nseen:
            problems.append("need %s: duplicate id" % nid)
        nseen.add(nid)
        if not (need.get("text") or "").strip():
            problems.append("need %s: no text" % nid)
        targets = need_targets(need)
        for target in targets:
            if target not in refs:
                problems.append("need %s: met_by names %s, which is not an endpoint or variant" % (nid, target))
        if not targets and not (need.get("gap") or "").strip():
            problems.append("need %s: no source and no stated gap" % nid)
    return problems


def need_targets(need):
    met_by = need.get("met_by")
    if isinstance(met_by, list):
        return [m for m in met_by if m]
    return [met_by] if met_by else []


def fill_path(template, params):
    """Substitute path parameters; refuse to send a request with a placeholder left in it."""
    path = template
    for key, val in (params or {}).items():
        path = path.replace("{%s}" % key, urllib.parse.quote(str(val), safe=""))
    left = re.findall(r"\{[^}/]+\}", path)
    if left:
        raise ValueError("path parameter not provided: %s" % ", ".join(left))
    return path


def auth_headers(contract, token):
    auth = contract.get("auth") or {}
    if not token or auth.get("kind", "none") == "none":
        return {}
    if auth.get("kind") == "header":
        return {auth.get("header") or "X-Api-Key": token}
    return {"Authorization": "Bearer " + token}


# ---------------------------------------------------------------- network guards

LOOPBACK = ("localhost", "127.0.0.1", "::1")


def _http_allowed(host):
    """Plain http is allowed only for loopback (the stub, and tests)."""
    return host in LOOPBACK


def _counts_as_sandbox(host):
    """A call counts as sandbox evidence only when it did not stay on this machine."""
    return host not in LOOPBACK


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the guards check one host, and a redirect would carry the
    credential to another one. The 3xx is returned as the observed status."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)
MAX_BODY = 1_000_000


# ---------------------------------------------------------------- the stub

def _compile_path(template):
    parts = re.split(r"(\{[^}/]+\})", template)
    rx = "".join("([^/]+)" if p.startswith("{") else re.escape(p) for p in parts)
    return re.compile("^" + rx + "$")


def make_handler(contract):
    routes = [(ep["method"].upper(), _compile_path(ep["path"]), ep) for ep in contract.get("endpoints", [])]
    # literal paths before templated ones, so /things/search is not swallowed by /things/{id}
    routes.sort(key=lambda r: (r[2]["path"].count("{"), -len(r[2]["path"])))
    auth = contract.get("auth") or {}
    required = [rh["name"] for rh in contract.get("required_headers", []) if rh.get("name")]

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
            for name in required:
                if not self.headers.get(name):
                    return self._send(401, {"error": "stub_missing_header", "header": name})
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
            resp = endpoint.get("response") or {}
            body = None
            if raw:
                try:
                    body = json.loads(raw.decode("utf-8"))
                except ValueError:
                    if schema:
                        return self._send(400, {"error": "stub_request_not_json"})
            if schema:
                problems = validate(schema, body)
                if problems:
                    return self._send(400, {"error": "stub_request_invalid", "details": problems})
            variants = resp.get("variants") or []
            if variants:
                variant = pick_variant(endpoint, body)
                if variant is None:
                    return self._send(400, {"error": "stub_no_matching_variant",
                                            "known": [v.get("id") for v in variants]})
                return self._send(int(variant.get("status", resp.get("status", 200))), variant.get("example", {}))
            return self._send(int(resp.get("status", 200)), resp.get("example", {}))

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

    return Handler


def start_stub(contract, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(contract))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------- verify

def _call(base, contract, ep, step):
    path = fill_path(ep["path"], step.get("path_params"))
    data = None
    headers = {rh["name"]: "stub-value" for rh in contract.get("required_headers", []) if rh.get("name")}
    headers.update(auth_headers(contract, "stub-token"))
    headers.update(step.get("headers") or {})
    if step.get("body") is not None:
        data = json.dumps(step["body"]).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    if step.get("inject"):
        headers["X-Stub-Inject"] = str(step["inject"])
    req = urllib.request.Request(base + path, data=data, method=ep["method"].upper(), headers=headers)
    try:
        with _OPENER.open(req, timeout=15) as resp:
            return resp.status, resp.read(MAX_BODY).decode("utf-8")
    except urllib.error.HTTPError as err:
        return err.code, err.read(MAX_BODY).decode("utf-8")


def run_verify(spike):
    contract = load_contract(spike)
    spath = Path(spike) / "scenarios.json"
    if not spath.is_file():
        raise SystemExit("no scenarios.json in %s (run init first)" % spike)
    scenarios = json.loads(spath.read_text(encoding="utf-8")).get("scenarios", [])
    problems = self_check(contract)
    results = []
    success_ok, failed, variants_passed = {}, set(), set()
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
                try:
                    status, raw = _call(base, contract, ep, step)
                except ValueError as exc:
                    failed.add(eid)
                    results.append({"scenario": sc.get("name"), "step": i, "endpoint": eid, "ok": False,
                                    "detail": str(exc)})
                    continue
                detail, ok = [], True
                resp = ep.get("response") or {}
                variant = pick_variant(ep, step.get("body"))
                good_status = (variant or {}).get("status", resp.get("status", 200))
                expect = step.get("expect_status", good_status)
                want_variant = step.get("expect_variant")
                if want_variant and (variant is None or variant.get("id") != want_variant):
                    ok = False
                    detail.append("expected variant %s, matched %s" % (want_variant, variant.get("id") if variant else "none"))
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
                if status == good_status and not step.get("inject"):
                    for p in validate((variant or {}).get("schema") or resp.get("schema"), body):
                        ok = False
                        detail.append(p)
                    if ok:
                        success_ok[eid] = success_ok.get(eid, 0) + 1
                        if variant:
                            variants_passed.add("%s/%s" % (eid, variant.get("id")))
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
        "scenarios_sha": scenarios_sha(spike),
        "contract_problems": problems,
        "results": results,
        "endpoints_passed": [] if problems else passed,
        "variants_passed": [] if problems else sorted(variants_passed),
        "endpoints_failed": sorted(failed),
        "endpoints_not_covered": sorted(ep["id"] for ep in contract.get("endpoints", []) if ep["id"] not in covered),
    }
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    (out / "verify.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


# ---------------------------------------------------------------- probe (one approved sandbox call)

PROD_HOST = re.compile(r"(^|[.-])(prod|prd|production|live)\d*([.-]|$)|^prod", re.I)


def run_probe(spike, endpoint_id, base_url, token_env, path_params, body, allow_write, not_production,
              sandbox_host=""):
    contract = load_contract(spike)
    ep = endpoint_by_id(contract, endpoint_id)
    base_url = (base_url or contract.get("base_url_sandbox") or "").rstrip("/")
    if not base_url:
        raise SystemExit("no sandbox base URL: set base_url_sandbox in contract.json or pass --base-url")
    parsed = urllib.parse.urlparse(base_url)
    host = parsed.hostname or ""
    if not _http_allowed(host):
        if parsed.scheme != "https":
            raise SystemExit("refusing %s: probes use https (http only for localhost)" % base_url)
        if PROD_HOST.search(host) and not not_production:
            raise SystemExit("refusing %s: the host looks like production. This workflow never calls "
                             "production. If it is a sandbox, pass --not-production after checking." % host)
        declared = urllib.parse.urlparse(contract.get("base_url_sandbox") or "").hostname
        if host != declared and host != sandbox_host:
            raise SystemExit("refusing %s: this host is not confirmed as a sandbox. Put it in "
                             "base_url_sandbox in contract.json, or pass --sandbox-host %s after checking it."
                             % (host, host))
    method = ep["method"].upper()
    if method not in ("GET", "HEAD") and not allow_write:
        raise SystemExit("%s is not read-only: pass --allow-write only after the PM approved this exact call" % method)
    auth = contract.get("auth") or {}
    env_name = token_env or auth.get("env_var") or ""
    token = os.environ.get(env_name, "") if env_name else ""
    if auth.get("kind", "none") != "none" and not token:
        raise SystemExit("credential not found: set the %s environment variable (it is never written to a file)"
                         % (env_name or "<unset>"))
    headers = {"Accept": "application/json"}
    for rh in contract.get("required_headers", []):
        value = os.environ.get(rh.get("env_var") or "", "")
        if not value:
            raise SystemExit("required header '%s' not found: set the %s environment variable"
                             % (rh.get("name"), rh.get("env_var")))
        headers[rh["name"]] = value
    headers.update(auth_headers(contract, token))
    try:
        path = fill_path(ep["path"], path_params)
    except ValueError as exc:
        raise SystemExit("refusing to call: %s (pass --path-param key=value)" % exc)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base_url + path, data=data, method=method, headers=headers)
    try:
        with _OPENER.open(req, timeout=15) as resp:
            status, raw, header_names = resp.status, resp.read(MAX_BODY).decode("utf-8", "replace"), sorted(resp.headers.keys())
    except urllib.error.HTTPError as err:
        status, raw, header_names = err.code, err.read(MAX_BODY).decode("utf-8", "replace"), sorted(err.headers.keys())
    try:
        parsed_body = json.loads(raw) if raw else None
        json_ok = True
    except ValueError:
        parsed_body, json_ok = None, False
    expected = (ep.get("response") or {}).get("status", 200)
    schema = (ep.get("response") or {}).get("schema")
    problems = validate(schema, parsed_body, redact=True) if json_ok else ["response was not JSON"]
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    seq = len(list(out.glob("probe-*.json"))) + 1
    evidence = {
        "kind": "probe",
        "seq": seq,
        "date": date.today().isoformat(),
        "contract_sha": contract_sha(spike),
        "endpoint": endpoint_id,
        "method": method,
        "host": host,
        "local": not _counts_as_sandbox(host),
        "expected_status": expected,
        "observed_status": status,
        "response_header_names": header_names,
        "response_shape": shape_of(parsed_body, schema) if json_ok else "not-json",
        "shape_problems": problems,
        "ok": status == expected and not problems,
    }
    (out / ("probe-%s-%d.json" % (endpoint_id, seq))).write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


# ---------------------------------------------------------------- verdict

def load_evidence(spike):
    c_sha, s_sha = contract_sha(spike), scenarios_sha(spike)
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
            if ev.get("contract_sha") != c_sha or (ev.get("kind") == "verify" and ev.get("scenarios_sha") != s_sha):
                stale.append(path.name)
                continue
            if ev.get("kind") == "verify":
                verify = ev
            elif ev.get("kind") == "probe":
                probes.append(ev)
    probes.sort(key=lambda p: p.get("seq", 0))
    return verify, probes, stale


def compute_levels(spike):
    contract = load_contract(spike)
    verify, probes, stale = load_evidence(spike)
    passed = set((verify or {}).get("endpoints_passed", []))
    newest = {}
    for p in probes:  # sorted by seq, so the last one wins: the newest call decides
        newest[p["endpoint"]] = p
    rows = []
    for ep in contract.get("endpoints", []):
        level = 1 if source_kind(ep) == "documented" else 0
        notes = []
        resp = ep.get("response") or {}
        variants = resp.get("variants") or []
        shape_note = ("stub passed, but the response shape is not documented, so the stub serves an "
                      "invented example; held at documented")
        if variants:
            hit = set((verify or {}).get("variants_passed", []))
            missing = [str(v.get("id")) for v in variants if "%s/%s" % (ep["id"], v.get("id")) not in hit]
            shape_ok = all(variant_documented(ep, v) and not weak_schema(v.get("schema") or resp.get("schema"))
                           for v in variants)
            if shape_ok and missing:
                shape_ok = False
                shape_note = ("stub passed, but no scenario passed for variant(s) %s; held at documented"
                              % ", ".join(missing))
        else:
            shape_ok = response_documented(ep) and not weak_schema(resp.get("schema"))
        if ep["id"] in passed:
            if level == 0:
                notes.append("stub passed, but the contract shape is assumed, so that proves nothing")
            elif not shape_ok:
                notes.append(shape_note)
            else:
                level = 2
        elif verify and ep["id"] in verify.get("endpoints_not_covered", []):
            notes.append("no scenario covers it")
        elif verify and ep["id"] in verify.get("endpoints_failed", []):
            notes.append("stub run failed")
        probe = newest.get(ep["id"])
        if probe:
            if probe.get("local"):
                notes.append("the newest call hit this machine, which does not count as a sandbox")
            elif not probe.get("ok"):
                notes.append("the newest sandbox call did not match the contract")
            elif level == 2:
                level = 3
            else:
                notes.append("the sandbox call matched, but the endpoint is not stub-verified on a documented "
                             "contract first, so it does not raise the level")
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
    real = [p for p in probes if not p.get("local")]
    row_by_id = {r["id"]: r for r in rows}
    hit = set((verify or {}).get("variants_passed", []))
    need_rows = []
    for need in contract.get("needs", []):
        targets = need_targets(need)
        levels = []
        for target in targets:
            epid, _, vid = target.partition("/")
            lv = row_by_id[epid]["level"] if epid in row_by_id else 0
            if vid and lv >= 2 and target not in hit:
                lv = 1
            levels.append(lv)
        lvl = min(levels) if levels else None
        need_rows.append({"id": need.get("id", ""), "for": need.get("for", ""), "text": need.get("text", ""),
                          "met_by": targets, "level": lvl,
                          "level_name": LEVEL_NAMES[lvl] if lvl is not None else "no data source",
                          "gap": need.get("gap", ""), "note": need.get("note", "")})
    unmet = [n for n in need_rows if n["level"] is None]
    unverified = []
    if source_kind({"source": (contract.get("auth") or {}).get("source")}) != "documented":
        unverified.append("authentication is assumed, not documented")
    below = [r for r in rows if r["level"] < 3]
    if below and not real:
        unverified.append("Nothing has been called in a real sandbox: every behavior above is read from the contract.")
    elif below:
        for r in below:
            if not any(p["endpoint"] == r["id"] for p in real):
                unverified.append("%s %s: no sandbox call yet" % (r["method"], r["path"]))
    if verify:
        for e in contract.get("endpoints", []):
            for err in e.get("errors", []):
                seen = any(p["endpoint"] == e["id"] and p["observed_status"] == err.get("status") for p in real)
                if not seen:
                    unverified.append("%s: %s response seen only on the stub" % (e["id"], err.get("status")))
    verdict = {
        "api": contract.get("api", ""),
        "date": date.today().isoformat(),
        "contract_sha": contract_sha(spike),
        "level": floor,
        "level_name": LEVEL_NAMES[floor],
        "words": VERDICT_WORDS[floor] + (
            " It covers only the needs that have a source: %d of %d have none, listed below." % (len(unmet), len(need_rows))
            if unmet else ""),
        "endpoints": rows,
        "needs": need_rows,
        "unmet_needs": len(unmet),
        "contract_problems": problems,
        "stale_evidence": stale,
        "unverified": unverified,
        "sandbox_statuses_seen": sorted("%s:%s" % (p["endpoint"], p["observed_status"]) for p in real),
    }
    out = Path(spike) / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdict.json").write_text(json.dumps(verdict, indent=2) + "\n", encoding="utf-8")
    return verdict


def render_verdict(v):
    head = "**Evidence level: %d of 3, %s**" % (v["level"], v["level_name"])
    if v.get("unmet_needs"):
        head += " (%d of %d needs have no data source)" % (v["unmet_needs"], len(v["needs"]))
    lines = [head, "", v["words"], ""]
    lines += ["| Endpoint | Critical | Level | Notes |", "|---|---|---|---|"]
    for r in v["endpoints"]:
        lines.append("| %s %s | %s | %d %s | %s |" % (r["method"], r["path"], "yes" if r["critical"] else "no",
                                                       r["level"], r["level_name"], "; ".join(r["notes"]) or ""))
    if v.get("needs"):
        lines += ["", "| Need | For | Served by | Level | Why not, or note |", "|---|---|---|---|---|"]
        for n in v["needs"]:
            lines.append("| %s | %s | %s | %s | %s |" % (
                n["text"], n["for"], ", ".join(n["met_by"]) or "nothing", n["level_name"],
                n["gap"] or n["note"] or ""))
    if v["contract_problems"]:
        lines += ["", "Contract problems (fix before trusting any level):"] + ["- " + p for p in v["contract_problems"]]
    if v["stale_evidence"]:
        lines += ["", "Ignored, because the contract or scenarios changed after it ran: " + ", ".join(v["stale_evidence"])]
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
    p.add_argument("--sandbox-host", default="", help="confirm this exact host is a sandbox (or set base_url_sandbox)")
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
        print(INIT_GUIDE.rstrip())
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
                       args.allow_write, args.not_production, args.sandbox_host)
        print("probe %s: expected %s, observed %s, shape problems: %d -> %s%s" % (
            ev["endpoint"], ev["expected_status"], ev["observed_status"], len(ev["shape_problems"]),
            "MATCH" if ev["ok"] else "NO MATCH",
            " (local host: does not count as a sandbox)" if ev["local"] else ""))
        return 0 if ev["ok"] else 1
    if args.cmd == "verdict":
        v = build_verdict(args.spike_dir)
        print(json.dumps(v, indent=2) if args.json else render_verdict(v))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
