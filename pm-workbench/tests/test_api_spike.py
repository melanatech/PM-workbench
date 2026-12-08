"""Tests for scripts/api_spike.py: the stub, the verify run, probe safety, and the evidence-level verdict."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import api_spike as sp  # noqa: E402


def make_contract(documented=True, with_error=True):
    src = {"kind": "documented", "ref": "repos/service@abc123:routes/orders.ts"} if documented else \
        {"kind": "assumed", "ref": ""}
    ep = {
        "id": "get-order", "method": "GET", "path": "/orders/{id}", "critical": True,
        "needed_for": "show the order in the flow", "source": src, "request": {"schema": {}},
        "response": {"status": 200,
                     "schema": {"type": "object", "required": ["id", "total"],
                                "properties": {"id": {"type": "string"}, "total": {"type": "number"}}},
                     "example": {"id": "o1", "total": 12.5}},
        "errors": [{"status": 429, "body": {"error": "rate_limited"}}] if with_error else [],
    }
    return {"api": "orders", "base_url_sandbox": "", "auth": {"kind": "bearer", "env_var": "SPIKE_TEST_TOKEN",
            "source": src}, "endpoints": [ep]}


SCENARIOS = {"scenarios": [
    {"name": "happy", "steps": [{"endpoint": "get-order", "path_params": {"id": "o1"}, "expect_status": 200,
                                  "expect_fields": ["id", "total"]}]},
    {"name": "throttled", "steps": [{"endpoint": "get-order", "path_params": {"id": "o1"}, "inject": 429,
                                      "expect_status": 429}]},
]}


class SpikeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "spike"
        self.dir.mkdir()
        self.addCleanup(self._tmp.cleanup)

    def write(self, contract, scenarios=SCENARIOS):
        (self.dir / "contract.json").write_text(json.dumps(contract), encoding="utf-8")
        (self.dir / "scenarios.json").write_text(json.dumps(scenarios), encoding="utf-8")


class ValidateTests(unittest.TestCase):
    def test_types_required_and_nested(self):
        schema = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"},
                  "tags": {"type": "array", "items": {"type": "string"}}}}
        self.assertEqual(sp.validate(schema, {"id": "a", "tags": ["x"]}), [])
        self.assertTrue(sp.validate(schema, {}))
        self.assertTrue(sp.validate(schema, {"id": 5}))
        self.assertTrue(sp.validate(schema, {"id": "a", "tags": [1]}))

    def test_bool_is_not_a_number(self):
        self.assertTrue(sp.validate({"type": "number"}, True))

    def test_shape_of_keeps_no_values_and_only_schema_declared_keys(self):
        schema = {"type": "object", "properties": {"email": {"type": "string"},
                  "items": {"type": "array", "items": {"type": "object", "properties": {"n": {"type": "integer"}}}}}}
        shape = sp.shape_of({"email": "someone@real.example", "items": [{"n": 3}]}, schema)
        self.assertEqual(shape, {"email": "string", "items": [{"n": "integer"}]})
        self.assertNotIn("real.example", json.dumps(shape))

    def test_shape_of_collapses_keys_the_schema_does_not_declare(self):
        shape = sp.shape_of({"jane@example.com": 1, "bob@example.com": 2}, {"type": "object", "properties": {}})
        self.assertEqual(shape, {"<undeclared keys>": 2})
        self.assertNotIn("example.com", json.dumps(shape))


class StubTests(SpikeCase):
    def setUp(self):
        super().setUp()
        self.contract = make_contract()
        self.server = sp.start_stub(self.contract)
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_serves_the_example_with_path_params(self):
        status, body = self.get("/orders/zzz", {"Authorization": "Bearer t"})
        self.assertEqual((status, body), (200, {"id": "o1", "total": 12.5}))

    def test_bearer_required(self):
        self.assertEqual(self.get("/orders/1")[0], 401)

    def test_unknown_route_is_404_not_a_pass(self):
        self.assertEqual(self.get("/nope", {"Authorization": "Bearer t"})[0], 404)

    def test_injects_a_documented_error(self):
        status, body = self.get("/orders/1", {"Authorization": "Bearer t", "X-Stub-Inject": "429"})
        self.assertEqual((status, body), (429, {"error": "rate_limited"}))

    def test_binds_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


class StubRoutingTests(SpikeCase):
    def test_literal_path_wins_over_a_template_declared_first(self):
        c = make_contract()
        c["endpoints"].insert(0, {"id": "by-id", "method": "GET", "path": "/things/{id}", "critical": False,
                                  "source": {"kind": "assumed", "ref": ""},
                                  "response": {"status": 200, "example": {"which": "by-id"}}})
        c["endpoints"].insert(1, {"id": "search", "method": "GET", "path": "/things/search", "critical": False,
                                  "source": {"kind": "assumed", "ref": ""},
                                  "response": {"status": 200, "example": {"which": "search"}}})
        server = sp.start_stub(c)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        req = urllib.request.Request("http://127.0.0.1:%d/things/search" % server.server_address[1],
                                     headers={"Authorization": "Bearer t"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read()), {"which": "search"})

    def test_required_headers_are_enforced_by_the_stub(self):
        c = make_contract()
        c["required_headers"] = [{"name": "x-store-id", "env_var": "SPIKE_TEST_STORE"}]
        server = sp.start_stub(c)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        base = "http://127.0.0.1:%d/orders/1" % server.server_address[1]
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(urllib.request.Request(base, headers={"Authorization": "Bearer t"}), timeout=5)
        self.assertEqual(cm.exception.code, 401)
        ok = urllib.request.urlopen(urllib.request.Request(
            base, headers={"Authorization": "Bearer t", "x-store-id": "s"}), timeout=5)
        self.assertEqual(ok.status, 200)


class VerifyTests(SpikeCase):
    def test_header_kind_auth_can_pass_verify(self):
        c = make_contract()
        c["auth"] = {"kind": "header", "header": "X-Api-Key", "env_var": "SPIKE_TEST_TOKEN",
                     "source": c["auth"]["source"]}
        self.write(c)
        ev = sp.run_verify(self.dir)
        self.assertEqual(ev["endpoints_failed"], [])
        self.assertEqual(ev["endpoints_passed"], ["get-order"])

    def test_unfilled_path_param_in_a_scenario_fails_the_step(self):
        self.write(make_contract(), {"scenarios": [{"name": "x", "steps": [{"endpoint": "get-order"}]}]})
        ev = sp.run_verify(self.dir)
        self.assertIn("get-order", ev["endpoints_failed"])
        self.assertIn("path parameter not provided", ev["results"][0]["detail"])

    def test_editing_the_scenarios_invalidates_the_verify_evidence(self):
        self.write(make_contract())
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 2)
        (self.dir / "scenarios.json").write_text(json.dumps({"scenarios": []}), encoding="utf-8")
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("verify.json", v["stale_evidence"])

    def test_passing_run_writes_evidence_tied_to_the_contract(self):
        self.write(make_contract())
        ev = sp.run_verify(self.dir)
        self.assertEqual(ev["endpoints_passed"], ["get-order"])
        self.assertEqual(ev["endpoints_failed"], [])
        self.assertEqual(ev["contract_sha"], sp.contract_sha(self.dir))
        self.assertTrue((self.dir / "evidence" / "verify.json").is_file())

    def test_scenario_expecting_a_missing_field_fails(self):
        self.write(make_contract(), {"scenarios": [{"name": "x", "steps": [
            {"endpoint": "get-order", "path_params": {"id": "1"}, "expect_fields": ["nope"]}]}]})
        ev = sp.run_verify(self.dir)
        self.assertIn("get-order", ev["endpoints_failed"])
        self.assertEqual(ev["endpoints_passed"], [])

    def test_example_that_breaks_its_own_schema_is_a_contract_problem(self):
        c = make_contract()
        c["endpoints"][0]["response"]["example"] = {"id": "o1"}  # total missing
        self.write(c)
        ev = sp.run_verify(self.dir)
        self.assertTrue(ev["contract_problems"])
        self.assertEqual(ev["endpoints_passed"], [])

    def test_endpoint_no_scenario_touches_is_reported(self):
        c = make_contract()
        c["endpoints"].append({"id": "list", "method": "GET", "path": "/orders", "critical": False,
                               "source": {"kind": "assumed", "ref": ""},
                               "response": {"status": 200, "example": {"items": []}}})
        self.write(c)
        self.assertEqual(sp.run_verify(self.dir)["endpoints_not_covered"], ["list"])


class VerdictTests(SpikeCase):
    def test_nothing_run_documented_is_level_1_not_feasible(self):
        self.write(make_contract(documented=True))
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertNotIn("feasible", v["words"].lower().replace("not feasible", ""))

    def test_stub_pass_on_documented_contract_is_level_2(self):
        self.write(make_contract(documented=True))
        sp.run_verify(self.dir)
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 2)
        self.assertIn("does not show the API behaves that way", v["words"])

    def test_stub_pass_on_assumed_contract_stays_level_0(self):
        self.write(make_contract(documented=False))
        sp.run_verify(self.dir)
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 0)
        self.assertIn("proves nothing", " ".join(v["endpoints"][0]["notes"]))

    def test_documented_requires_a_ref(self):
        c = make_contract(documented=True)
        c["endpoints"][0]["source"] = {"kind": "documented", "ref": "  "}
        self.write(c)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 0)

    def test_editing_the_contract_invalidates_old_evidence(self):
        self.write(make_contract())
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 2)
        c = make_contract()
        c["endpoints"][0]["response"]["example"] = {"id": "o2", "total": 1}
        self.write(c)
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("verify.json", v["stale_evidence"])

    def test_level_is_the_weakest_critical_endpoint(self):
        c = make_contract()
        c["endpoints"].append({"id": "cancel", "method": "POST", "path": "/orders/{id}/cancel", "critical": True,
                               "source": {"kind": "assumed", "ref": ""},
                               "response": {"status": 200, "example": {"ok": True}}})
        self.write(c)
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 0)

    def test_non_critical_endpoint_does_not_drag_the_level_down(self):
        c = make_contract()
        c["endpoints"].append({"id": "extra", "method": "GET", "path": "/extra", "critical": False,
                               "source": {"kind": "assumed", "ref": ""},
                               "response": {"status": 200, "example": {}}})
        self.write(c)
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 2)

    def test_error_responses_seen_only_on_the_stub_are_listed_as_unproven(self):
        self.write(make_contract())
        sp.run_verify(self.dir)
        v = sp.build_verdict(self.dir)
        self.assertTrue(any("429" in u for u in v["unverified"]))


class _Sandbox(BaseHTTPRequestHandler):
    status = 200
    body = {"id": "o9", "total": 3}
    seen_auth = []
    redirect_to = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).seen_auth.append(self.headers.get("Authorization"))
        if type(self).redirect_to:
            self.send_response(302)
            self.send_header("Location", type(self).redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = json.dumps(type(self).body).encode()
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


class ProbeTests(SpikeCase):
    def setUp(self):
        super().setUp()
        _Sandbox.status, _Sandbox.body, _Sandbox.seen_auth, _Sandbox.redirect_to = 200, {"id": "o9", "total": 3}, [], None
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Sandbox)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        os.environ["SPIKE_TEST_TOKEN"] = "sekret-value"
        self.addCleanup(lambda: os.environ.pop("SPIKE_TEST_TOKEN", None))
        self.write(make_contract())
        sp.run_verify(self.dir)  # level 3 is only reachable through level 2
        # the throwaway server is on loopback; pretend it is a remote sandbox for these tests
        real = sp._counts_as_sandbox
        sp._counts_as_sandbox = lambda host: True
        self.addCleanup(lambda: setattr(sp, "_counts_as_sandbox", real))

    def probe(self, **kw):
        args = dict(spike=self.dir, endpoint_id="get-order", base_url=self.base, token_env="",
                    path_params={"id": "o9"}, body=None, allow_write=False, not_production=False)
        args.update(kw)
        return sp.run_probe(**args)

    def test_matching_sandbox_call_raises_the_level_to_3(self):
        ev = self.probe()
        self.assertTrue(ev["ok"])
        self.assertEqual(_Sandbox.seen_auth, ["Bearer sekret-value"])
        self.assertEqual(sp.build_verdict(self.dir)["level"], 3)

    def test_evidence_holds_shape_and_status_never_values_or_the_token(self):
        self.probe()
        text = "".join(p.read_text() for p in (self.dir / "evidence").glob("probe-*.json"))
        self.assertNotIn("sekret-value", text)
        self.assertNotIn("o9", text)
        self.assertIn('"total": "integer"', text)

    def test_wrong_shape_from_the_sandbox_does_not_count(self):
        _Sandbox.body = {"id": "o9"}
        ev = self.probe()
        self.assertFalse(ev["ok"])
        self.assertLess(sp.build_verdict(self.dir)["level"], 3)

    def test_wrong_status_does_not_count(self):
        _Sandbox.status = 500
        self.assertFalse(self.probe()["ok"])

    def test_missing_credential_stops_before_any_request(self):
        os.environ.pop("SPIKE_TEST_TOKEN")
        with self.assertRaises(SystemExit) as cm:
            self.probe()
        self.assertIn("SPIKE_TEST_TOKEN", str(cm.exception))
        self.assertEqual(_Sandbox.seen_auth, [])

    def test_write_methods_need_an_explicit_flag(self):
        c = make_contract()
        c["endpoints"][0]["method"] = "POST"
        self.write(c)
        with self.assertRaises(SystemExit) as cm:
            self.probe()
        self.assertIn("--allow-write", str(cm.exception))
        self.assertEqual(_Sandbox.seen_auth, [])

    def test_refuses_plain_http_off_localhost(self):
        with self.assertRaises(SystemExit):
            self.probe(base_url="http://sandbox.example.com")

    def test_refuses_a_production_looking_host(self):
        with self.assertRaises(SystemExit) as cm:
            self.probe(base_url="https://api.production.example.com")
        self.assertIn("production", str(cm.exception))

    def test_production_looking_host_allowed_only_with_the_explicit_flag(self):
        with self.assertRaises(Exception) as cm:  # passes both guards, then fails to connect
            self.probe(base_url="https://api.production.invalid", not_production=True,
                       sandbox_host="api.production.invalid")
        self.assertNotIn("looks like production", str(cm.exception))
        self.assertNotIn("not confirmed", str(cm.exception))

    def test_prod_name_variants_are_caught(self):
        for host in ("prodapi.example.com", "api-prod1.example.com", "api.prd.example.com", "live2.example.com"):
            with self.assertRaises(SystemExit) as cm:
                self.probe(base_url="https://" + host)
            self.assertIn("production", str(cm.exception), host)

    def test_an_unconfirmed_remote_host_is_refused_even_if_it_does_not_look_like_production(self):
        with self.assertRaises(SystemExit) as cm:
            self.probe(base_url="https://api.stripe.example.com")
        self.assertIn("not confirmed as a sandbox", str(cm.exception))
        self.assertEqual(_Sandbox.seen_auth, [])

    def test_the_contracts_own_sandbox_host_is_confirmed(self):
        c = make_contract()
        c["base_url_sandbox"] = "https://sandbox.example.invalid"
        self.write(c)
        with self.assertRaises(Exception) as cm:  # host guard passes; connection then fails
            self.probe(base_url="")
        self.assertNotIn("not confirmed", str(cm.exception))

    def test_a_redirect_is_never_followed_and_never_carries_the_token(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), _Sandbox)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (other.shutdown(), other.server_close()))
        _Sandbox.redirect_to = "http://localhost:%d/elsewhere" % other.server_address[1]
        self.addCleanup(lambda: setattr(_Sandbox, "redirect_to", None))
        ev = self.probe()
        self.assertEqual(ev["observed_status"], 302)
        self.assertFalse(ev["ok"])
        self.assertEqual(_Sandbox.seen_auth, ["Bearer sekret-value"])  # only the first server saw it, once
        self.assertEqual(sp.build_verdict(self.dir)["level"], 2)

    def test_a_call_that_stayed_on_this_machine_never_counts_as_sandbox_evidence(self):
        sp._counts_as_sandbox = lambda host: host not in sp.LOOPBACK  # the real rule
        ev = self.probe()
        self.assertTrue(ev["local"])
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 2)
        self.assertIn("does not count as a sandbox", " ".join(v["endpoints"][0]["notes"]))

    def test_level_3_needs_level_2_first(self):
        (self.dir / "evidence" / "verify.json").unlink()
        self.probe()
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("does not raise the level", " ".join(v["endpoints"][0]["notes"]))

    def test_a_failed_stub_run_blocks_level_3(self):
        self.write(make_contract(), {"scenarios": [{"name": "x", "steps": [
            {"endpoint": "get-order", "path_params": {"id": "1"}, "expect_fields": ["nope"]}]}]})
        sp.run_verify(self.dir)
        self.probe()
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("stub run failed", " ".join(v["endpoints"][0]["notes"]))

    def test_a_later_mismatch_overrides_an_earlier_match(self):
        self.probe()
        self.assertEqual(sp.build_verdict(self.dir)["level"], 3)
        _Sandbox.status = 500
        self.probe()
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 2)
        self.assertIn("newest sandbox call did not match", " ".join(v["endpoints"][0]["notes"]))
        _Sandbox.status = 200
        self.probe()
        self.assertEqual(sp.build_verdict(self.dir)["level"], 3)

    def test_an_empty_response_schema_cannot_confirm_anything(self):
        c = make_contract()
        c["endpoints"][0]["response"]["schema"] = {}
        self.write(c)
        sp.run_verify(self.dir)
        _Sandbox.body = {"anything": "at all"}
        self.probe()
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("not documented", " ".join(v["endpoints"][0]["notes"]))

    def test_undocumented_response_rows_hold_the_endpoint_at_documented(self):
        c = make_contract()
        c["endpoints"][0]["response"]["source"] = {"kind": "assumed", "ref": ""}
        self.write(c)
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 1)

    def test_enum_mismatch_and_map_keys_never_reach_the_evidence_files(self):
        c = make_contract()
        c["endpoints"][0]["response"]["schema"] = {
            "type": "object", "required": ["id"],
            "properties": {"id": {"type": "string"}, "kind": {"type": "string", "enum": ["a", "b"]},
                           "by_email": {"type": "object"}}}
        c["endpoints"][0]["response"]["example"] = {"id": "x", "kind": "a", "by_email": {}}
        self.write(c)
        _Sandbox.body = {"id": "o9", "kind": "jane.doe@example.com", "by_email": {"bob@example.com": 1}}
        self.probe()
        text = "".join(p.read_text() for p in (self.dir / "evidence").glob("probe-*.json"))
        self.assertNotIn("jane.doe", text)
        self.assertNotIn("bob@example", text)
        self.assertIn("<undeclared keys>", text)

    def test_unfilled_path_placeholder_is_refused(self):
        with self.assertRaises(SystemExit) as cm:
            self.probe(path_params={})
        self.assertIn("path parameter not provided", str(cm.exception))
        self.assertEqual(_Sandbox.seen_auth, [])

    def test_a_missing_required_header_stops_before_any_request(self):
        c = make_contract()
        c["required_headers"] = [{"name": "x-store-id", "env_var": "SPIKE_TEST_STORE"}]
        self.write(c)
        os.environ.pop("SPIKE_TEST_STORE", None)
        with self.assertRaises(SystemExit) as cm:
            self.probe()
        self.assertIn("SPIKE_TEST_STORE", str(cm.exception))
        self.assertEqual(_Sandbox.seen_auth, [])

    def test_no_base_url_anywhere_stops(self):
        with self.assertRaises(SystemExit):
            self.probe(base_url="")


class CliTests(SpikeCase):
    def test_init_scaffolds_then_refuses_to_overwrite(self):
        target = Path(self._tmp.name) / "new"
        self.assertEqual(sp.main(["init", "--spike-dir", str(target), "--api", "orders"]), 0)
        data = json.loads((target / "contract.json").read_text())
        self.assertEqual(data["api"], "orders")
        self.assertEqual(data["endpoints"][0]["source"]["kind"], "assumed")
        with self.assertRaises(SystemExit):
            sp.main(["init", "--spike-dir", str(target), "--api", "orders"])

    def test_init_prints_a_field_guide(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sp.main(["init", "--spike-dir", str(Path(self._tmp.name) / "g"), "--api", "x"])
        self.assertIn("required_headers", buf.getvalue())
        self.assertIn("endpoints[].source", buf.getvalue())

    def test_scaffold_passes_its_own_verify_but_stays_at_level_0(self):
        target = Path(self._tmp.name) / "new"
        sp.main(["init", "--spike-dir", str(target), "--api", "orders"])
        self.assertEqual(sp.main(["verify", "--spike-dir", str(target)]), 0)
        self.assertEqual(sp.build_verdict(target)["level"], 0)

    def test_verify_exit_code_is_nonzero_on_failure(self):
        self.write(make_contract(), {"scenarios": [{"name": "x", "steps": [
            {"endpoint": "get-order", "path_params": {"id": "1"}, "expect_fields": ["nope"]}]}]})
        self.assertEqual(sp.main(["verify", "--spike-dir", str(self.dir)]), 1)

    def test_render_states_the_level_in_words(self):
        self.write(make_contract())
        sp.run_verify(self.dir)
        text = sp.render_verdict(sp.build_verdict(self.dir))
        self.assertIn("Evidence level: 2 of 3, stub-verified", text)
        self.assertIn("Not proven:", text)


def variant_contract(documented=True):
    src = {"kind": "documented", "ref": "repos/svc@abc:routes/data.ts"} if documented else {"kind": "assumed", "ref": ""}
    rows = lambda props: {"type": "object", "required": ["data"], "properties": {
        "data": {"type": "array", "items": {"type": "object", "properties": props}}}}
    return {"api": "data", "base_url_sandbox": "", "auth": {"kind": "none", "source": src}, "endpoints": [{
        "id": "run", "method": "POST", "path": "/data", "critical": True, "source": src,
        "request": {"schema": {"type": "object", "required": ["q"]}},
        "response": {"status": 200, "source": src, "variants": [
            {"id": "by-status", "when": {"q.sheet": "orders", "q.dims": ["status"]},
             "schema": rows({"status": {"type": "string"}, "count": {"type": "integer"}}),
             "example": {"data": [{"status": "OPEN", "count": 2}]}},
            {"id": "by-day", "when": {"q.sheet": "orders", "q.dims": ["day"]},
             "schema": rows({"day": {"type": "string"}, "total": {"type": "integer"}}),
             "example": {"data": [{"day": "2026-01-01", "total": 5}]}}]},
        "errors": []}]}


def variant_steps(*ids):
    bodies = {"by-status": {"q": {"sheet": "orders", "dims": ["status", "x"]}},
              "by-day": {"q": {"sheet": "orders", "dims": ["day"]}}}
    return {"scenarios": [{"name": i, "steps": [{"endpoint": "run", "body": bodies[i], "expect_variant": i,
                                                  "expect_fields": ["data"]}]} for i in ids]}


class WeakSchemaTests(unittest.TestCase):
    def test_nested_open_rows_make_the_schema_weak(self):
        rows_open = {"type": "object", "required": ["data"], "properties": {"data": {"type": "array", "items": {"type": "object"}}}}
        self.assertTrue(sp.weak_schema(rows_open))
        rows_real = {"type": "object", "required": ["data"], "properties": {"data": {
            "type": "array", "items": {"type": "object", "properties": {"n": {"type": "integer"}}}}}}
        self.assertFalse(sp.weak_schema(rows_real))

    def test_an_optional_open_property_does_not_make_it_weak(self):
        schema = {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}, "extra": {"type": "object"}}}
        self.assertFalse(sp.weak_schema(schema))


class VariantTests(SpikeCase):
    def test_the_stub_answers_the_variant_the_request_matches(self):
        c = variant_contract()
        server = sp.start_stub(c)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        def post(body):
            req = urllib.request.Request("http://127.0.0.1:%d/data" % server.server_address[1],
                                         data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        self.assertEqual(post({"q": {"sheet": "orders", "dims": ["status"]}})[1]["data"][0]["status"], "OPEN")
        self.assertEqual(post({"q": {"sheet": "orders", "dims": ["day"]}})[1]["data"][0]["day"], "2026-01-01")
        status, body = post({"q": {"sheet": "orders", "dims": ["other"]}})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "stub_no_matching_variant")

    def test_every_variant_exercised_and_documented_reaches_level_2(self):
        self.write(variant_contract(), variant_steps("by-status", "by-day"))
        ev = sp.run_verify(self.dir)
        self.assertEqual(ev["endpoints_failed"], [])
        self.assertEqual(ev["variants_passed"], ["run/by-day", "run/by-status"])
        self.assertEqual(sp.build_verdict(self.dir)["level"], 2)

    def test_an_unexercised_variant_holds_the_endpoint_at_documented(self):
        self.write(variant_contract(), variant_steps("by-status"))
        sp.run_verify(self.dir)
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 1)
        self.assertIn("by-day", " ".join(v["endpoints"][0]["notes"]))

    def test_a_step_expecting_the_wrong_variant_fails(self):
        steps = variant_steps("by-status")
        steps["scenarios"][0]["steps"][0]["expect_variant"] = "by-day"
        self.write(variant_contract(), steps)
        ev = sp.run_verify(self.dir)
        self.assertIn("run", ev["endpoints_failed"])
        self.assertIn("expected variant by-day", ev["results"][0]["detail"])

    def test_one_assumed_variant_holds_the_whole_endpoint_down(self):
        c = variant_contract()
        c["endpoints"][0]["response"]["variants"][1]["source"] = {"kind": "assumed", "ref": ""}
        self.write(c, variant_steps("by-status", "by-day"))
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 1)

    def test_a_variant_with_open_rows_cannot_reach_level_2(self):
        c = variant_contract()
        c["endpoints"][0]["response"]["variants"][0]["schema"] = {"type": "object", "required": ["data"],
            "properties": {"data": {"type": "array", "items": {"type": "object"}}}}
        self.write(c, variant_steps("by-status", "by-day"))
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["level"], 1)

    def test_contract_problems_catch_a_variant_with_no_when_or_a_duplicate_id(self):
        c = variant_contract()
        c["endpoints"][0]["response"]["variants"][0]["when"] = {}
        c["endpoints"][0]["response"]["variants"][1]["id"] = "by-status"
        problems = sp.self_check(c)
        self.assertTrue(any("no `when`" in p for p in problems))
        self.assertTrue(any("duplicate variant id" in p for p in problems))

    def test_list_values_in_when_mean_contains_all(self):
        self.assertTrue(sp.variant_matches({"a.b": ["x", "y"]}, {"a": {"b": ["y", "x", "z"]}}))
        self.assertFalse(sp.variant_matches({"a.b": ["x", "q"]}, {"a": {"b": ["x"]}}))
        self.assertFalse(sp.variant_matches({"a.b": 1}, {"a": {}}))


class NeedsTests(SpikeCase):
    def contract_with_needs(self, needs):
        c = make_contract()
        c["needs"] = needs
        return c

    def test_an_unmet_need_is_a_gap_the_verdict_leads_with(self):
        c = self.contract_with_needs([
            {"id": "n1", "for": "flow", "text": "the order", "met_by": "get-order"},
            {"id": "n2", "for": "flow", "text": "who did it", "met_by": None, "gap": "no such member"}])
        self.write(c)
        sp.run_verify(self.dir)
        v = sp.build_verdict(self.dir)
        self.assertEqual(v["level"], 2)
        self.assertEqual(v["unmet_needs"], 1)
        self.assertIn("1 of 2 have none", v["words"])
        text = sp.render_verdict(v)
        self.assertIn("(1 of 2 needs have no data source)", text.splitlines()[0])
        self.assertIn("no such member", text)

    def test_a_need_takes_the_level_of_what_serves_it(self):
        c = self.contract_with_needs([{"id": "n1", "for": "f", "text": "t", "met_by": ["get-order"]}])
        self.write(c)
        self.assertEqual(sp.build_verdict(self.dir)["needs"][0]["level"], 1)
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["needs"][0]["level"], 2)

    def test_a_need_served_by_an_unexercised_variant_stays_at_documented(self):
        c = variant_contract()
        c["needs"] = [{"id": "n1", "for": "f", "text": "t", "met_by": "run/by-day"}]
        self.write(c, variant_steps("by-status"))
        sp.run_verify(self.dir)
        self.assertEqual(sp.build_verdict(self.dir)["needs"][0]["level"], 1)

    def test_contract_problems_catch_bad_needs(self):
        c = self.contract_with_needs([
            {"id": "a", "text": "t", "met_by": "nope"},
            {"id": "a", "text": "", "met_by": None, "gap": "x"},
            {"id": "b", "text": "t", "met_by": None}])
        problems = " | ".join(sp.self_check(c))
        self.assertIn("not an endpoint or variant", problems)
        self.assertIn("duplicate id", problems)
        self.assertIn("no text", problems)
        self.assertIn("no source and no stated gap", problems)

    def test_a_contract_with_no_needs_renders_as_before(self):
        self.write(make_contract())
        sp.run_verify(self.dir)
        text = sp.render_verdict(sp.build_verdict(self.dir))
        self.assertNotIn("needs have no data source", text)
        self.assertNotIn("| Need |", text)


if __name__ == "__main__":
    unittest.main()
