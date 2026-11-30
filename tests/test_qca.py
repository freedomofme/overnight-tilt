import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from tools import qca


FAKE_PAT = "fake-pat-for-qca-unit-tests-only"
PREFIX = "/api/v1/forward"
COORDINATOR = "tmpl_2fa348ebeaf9167fd2e125c4"
CHILDREN = (
    "tmpl_8f7fcb9f8a5dcb66f5ed39f4",
    "tmpl_2926c2a70e0c237f830318f2",
    "tmpl_e2a6d7cd572743c35a9df9d3",
)
OWNER = "idn_owner"
BEGIN = "DECISIONS_JSONL_BEGIN"
END = "DECISIONS_JSONL_END"
UNSET = object()


def page(*items, more=False, cursor=None):
    return {
        "data": list(items),
        "first_id": items[0].get("id") if items else None,
        "last_id": cursor or (items[-1].get("id") if items else None),
        "has_more": more,
    }


def identity(identifier=OWNER, **changes):
    result = {
        "id": identifier, "external_id": "owner@example.test", "name": "Owner",
        "identity_type": "normal", "enabled": True,
    }
    result.update(changes)
    return result


def message(text, identifier="evt_final"):
    return {"id": identifier, "type": "agent.message",
            "content": [{"type": "text", "text": text}]}


def idle(identifier="evt_idle"):
    return {"id": identifier, "type": "session.status_idle", "stop_reason": None}


def decision(**changes):
    result = {
        "cycle_id": "cycle_one", "symbol": "US.QQQ", "action": "HOLD",
        "order_id": None, "ts_et": "2026-11-19T15:45:00-05:00",
        "equity_after": 101234.5,
    }
    result.update(changes)
    return result


def block(*rows):
    return "\n".join([BEGIN, *(json.dumps(row) for row in rows), END])


def values(value):
    """Inspect unspecified presentation/state layouts without fixing their schema."""
    if isinstance(value, dict):
        for item in value.values():
            yield from values(item)
    elif isinstance(value, list):
        for item in value:
            yield from values(item)
    else:
        yield value


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = self.code = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class FakeHTTP:
    """Finite scripted transport. Authorization is retained only in test memory."""

    def __init__(self, case):
        self.case = case
        self.steps = []
        self.calls = []
        self.optional = {}

    def expect(self, method, path, response, *, query=None, exact_query=False,
               body=UNSET, status=200):
        self.steps.append((method, path, response, query, exact_query, body, status))
        return self

    def allow_get(self, path, response):
        self.optional[path] = response
        return self

    def __call__(self, request, timeout=30):
        self.case.assertIsInstance(request, Request)
        self.case.assertEqual(timeout, 30)
        parsed = urlsplit(request.full_url)
        self.case.assertEqual((parsed.scheme, parsed.netloc), ("https", "api.qoder.com"))
        self.case.assertTrue(parsed.path.startswith(PREFIX + "/"))
        path = parsed.path[len(PREFIX):]
        method = request.get_method()
        query = parse_qs(parsed.query, keep_blank_values=True)
        body = None if request.data is None else json.loads(request.data)
        auth = request.get_header("Authorization")
        self.case.assertEqual(auth, "Bearer " + FAKE_PAT)
        self.calls.append({"method": method, "path": path, "query": query,
                           "pathquery": parsed.path + ("?" + parsed.query if parsed.query else ""),
                           "body": body, "authorization": auth})
        self.case.assertLessEqual(len(self.calls), 100, "HTTP must not loop indefinitely")
        if (method == "GET" and path in self.optional
                and (not self.steps or self.steps[0][:2] != (method, path))):
            return Response(copy.deepcopy(self.optional[path]))
        self.case.assertTrue(self.steps, f"Unexpected HTTP: {method} {path}")
        expected = self.steps.pop(0)
        wanted_method, wanted_path, payload, wanted_query, exact, wanted_body, status = expected
        self.case.assertEqual((method, path), (wanted_method, wanted_path))
        if wanted_query is not None:
            normalized = {key: [str(x) for x in val] if isinstance(val, list) else [str(val)]
                          for key, val in wanted_query.items()}
            if exact:
                self.case.assertEqual(query, normalized)
            else:
                for key, val in normalized.items():
                    self.case.assertEqual(query.get(key), val, f"Query field {key}")
        if wanted_body is not UNSET:
            self.case.assertEqual(body, wanted_body)
        if isinstance(payload, Exception):
            raise payload
        return Response(copy.deepcopy(payload), status)

    def done(self):
        self.case.assertEqual(self.steps, [], "Required fake requests were not made")


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []
        self.reads = 0

    def clock(self):
        self.reads += 1
        if self.reads > 100:
            raise AssertionError("Polling failed to terminate")
        return self.now

    def sleep(self, seconds):
        if seconds < 0 or len(self.sleeps) >= 30:
            raise AssertionError("Invalid or unbounded polling")
        self.sleeps.append(seconds)
        self.now += max(seconds, 0.01)


class QcaCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="qca-contract-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        (self.root / ".env").write_text("QODER_PAT=" + FAKE_PAT + "\n", encoding="utf-8")
        self.env_patch = patch.dict(os.environ, {}, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        # Even an implementation which ignores the injection cannot use real HTTP.
        for target in ("socket.create_connection", "socket.socket.connect",
                       "urllib.request.urlopen", "urllib.request.OpenerDirector.open"):
            guard = patch(target, side_effect=AssertionError("Real network is forbidden in tests"))
            guard.start()
            self.addCleanup(guard.stop)
        self.fake = FakeHTTP(self)
        self.timer = FakeTime()

    def cli(self, argv, fake=None, *, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = qca.main(argv, transport=self.fake if fake is None else fake,
                              root=self.root, output=out, sleep=self.timer.sleep,
                              clock=self.timer.clock)
        self.assertIsInstance(result, int, "main must return an exit code")
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        self.text = self.stdout + self.stderr
        self.assertNotIn(FAKE_PAT, self.text)
        self.assertNotIn("Traceback", self.text)
        rows = [json.loads(line) for line in self.stdout.splitlines() if line.strip()]
        self.assertTrue(all(isinstance(row, dict) for row in rows), "stdout is JSON objects, one per line")
        if success is True:
            self.assertEqual(result, 0, self.text)
        elif success is False:
            self.assertNotEqual(result, 0, "Command must fail closed")
        return result, rows

    def snapshot(self):
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    def seed_logs(self, rows=(), state=None):
        legacy = {"ts_et": "2026-11-10T10:00:00-05:00", "symbol": "US.QQQ",
                  "action": "MECHANICS", "order_id": "legacy_order"}
        text = json.dumps(legacy, separators=(",", ":")) + "\n"
        text += "".join(json.dumps(row) + "\n" for row in rows)
        (self.logs / "decision_log.jsonl").write_text(text, encoding="utf-8")
        self.legacy_state = {"peak_equity": 120000, "day_start_equity": 100000,
                             "halted": False, "legacy_observation": {"verified": True}}
        if state:
            self.legacy_state.update(state)
        (self.logs / "state.json").write_text(json.dumps(self.legacy_state), encoding="utf-8")
        return text

    def ledger_rows(self):
        return [json.loads(line) for line in (self.logs / "decision_log.jsonl").read_text().splitlines()]

    def state(self):
        return json.loads((self.logs / "state.json").read_text())

    def assert_legacy_state(self):
        state = self.state()
        for key, val in self.legacy_state.items():
            self.assertEqual(state[key], val)

    def schedule(self, schedule_id="schd_one", **changes):
        result = {"id": schedule_id, "identity_id": OWNER, "template_id": COORDINATOR,
                  "environment_id": "env_test", "name": "test",
                  "execution": {"session_mode": "new_session"}}
        result.update(changes)
        return result

    def ledger_args(self, *schedules):
        args = ["ledger", "pull", "--identity", OWNER, "--logs-dir", str(self.logs)]
        for schedule_id in schedules or ("schd_one",):
            args.extend(["--schedule", schedule_id])
        return args

    def ledger_source(self, text, *, run_id="srun_one", session_id="sess_execution",
                      status="completed", schedule_id="schd_one", fake=None):
        fake = self.fake if fake is None else fake
        run = {"id": run_id, "schedule_id": schedule_id, "identity_id": OWNER,
               "status": status, "session_id": session_id,
               "source_session_id": "sess_source_never_read"}
        fake.expect("GET", "/schedules/" + schedule_id, self.schedule(schedule_id))
        fake.expect("GET", "/schedule_runs", page(run),
                    query={"identity_id": OWNER, "schedule_id": schedule_id})
        fake.allow_get("/schedule_runs/" + run_id, run)
        fake.expect("GET", "/sessions/" + session_id + "/events",
                    page(message(text), idle()), query={"order": "asc"})
        return run

    def session_args(self, text="hello", timeout="10"):
        return ["session", "run", "--template", "tmpl_test", "--identity", OWNER,
                "--message", text, "--timeout", timeout, "--poll-interval", "1"]

    def session_start(self, *, text="hello", status="idle"):
        self.fake.expect("POST", "/sessions", {"id": "sess_one", "status": "idle"},
                         body={"template_id": "tmpl_test", "identity_id": OWNER}, status=201)
        self.fake.expect("POST", "/sessions/sess_one/events",
                         {"data": [{"id": "evt_user", "type": "user.message"}]},
                         body={"events": [{"type": "user.message", "content": [
                             {"type": "text", "text": text}]}]})
        self.fake.allow_get("/sessions/sess_one", {"id": "sess_one", "status": status})

    def schedule_args(self, policy=None):
        return ["schedule", "create", "--identity", OWNER, "--template", "tmpl_test",
                "--environment", "env_test", "--name", "test", "--message", "hi",
                "--trigger-policy", json.dumps(policy or {"type": "manual"})]

    def schedule_body(self, policy):
        return {"identity_id": OWNER, "template_id": "tmpl_test", "environment_id": "env_test",
                "name": "test", "initial_events": [{"type": "user.message", "content": "hi"}],
                "trigger_policy": policy}


class AuthenticationAndTransportTests(QcaCase):
    def test_token_environment_precedes_temp_dotenv_and_dotenv_fallback(self):
        self.assertEqual(qca.load_token(self.root, {}), FAKE_PAT)
        self.assertEqual(qca.load_token(self.root, {"QODER_PAT": "another-fake-token"}),
                         "another-fake-token")
        (self.root / ".env").write_text("# fixture\nQODER_PAT='" + FAKE_PAT + "'\n")
        self.assertEqual(qca.load_token(self.root, {}), FAKE_PAT)

    def test_missing_pat_is_clean_failure_without_http(self):
        (self.root / ".env").unlink()
        self.cli(["whoami"], success=False)
        self.assertIn("QODER_PAT", self.text)
        self.assertEqual(self.fake.calls, [])

    def test_invalid_tokens_are_clean_errors_without_http(self):
        for token in ("bad token", "bad\ntoken", "bad\r\nAuthorization: evil"):
            with self.subTest(token=repr(token)), patch.dict(os.environ, {"QODER_PAT": token}, clear=True):
                self.cli(["whoami"], success=False)
                self.assertNotIn(token, self.text)
                self.assertEqual(self.fake.calls, [])

    def test_whoami_probes_auth_not_caller_identity(self):
        self.fake.expect("GET", "/templates", page(), query={"limit": 1}, exact_query=True)
        _, rows = self.cli(["whoami"])
        self.fake.done()
        self.assertTrue(rows)
        self.assertRegex(self.text.lower(), r"auth|probe")
        self.assertNotIn("identity_id", rows[-1])
        self.assertNotIn("caller_id", rows[-1])

    def test_http_error_body_and_reason_never_echo_pat(self):
        failure = HTTPError("https://api.qoder.com/", 401, FAKE_PAT, {},
                            io.BytesIO(("server echoed " + FAKE_PAT).encode()))
        self.fake.expect("GET", "/templates", failure)
        with patch.dict(os.environ, {"QODER_PAT": FAKE_PAT}, clear=True):
            self.cli(["whoami"], success=False)
        self.fake.done()
        self.assertIn("401", self.text)

    def test_client_emit_redacts_token_in_nested_output(self):
        out = io.StringIO()
        client = qca.Client(FAKE_PAT, transport=self.fake, output=out)
        client.emit({"message": "echo " + FAKE_PAT, "nested": {"credential": FAKE_PAT}})
        self.assertNotIn(FAKE_PAT, out.getvalue())
        self.assertIsInstance(json.loads(out.getvalue()), dict)
        self.assertEqual(self.fake.calls, [])

    def test_redirect_handler_refuses_other_origins(self):
        with self.assertRaises(qca.ClientError):
            qca.NoRedirect().redirect_request(
                Request("https://api.qoder.com/api/v1/forward/templates"), None, 302,
                "Moved", {}, "https://elsewhere.invalid/stolen")
        self.assertEqual(self.fake.calls, [])

    def test_repeated_pagination_cursor_fails_without_looping(self):
        self.fake.expect("GET", "/templates", page({"id": "tmpl_one"}, more=True))
        self.fake.expect("GET", "/templates", page({"id": "tmpl_one"}, more=True),
                         query={"after_id": "tmpl_one", "order": "asc"})
        client = qca.Client(FAKE_PAT, transport=self.fake, output=io.StringIO())
        with self.assertRaises(qca.ClientError):
            list(client.pages("/templates"))
        self.fake.done()


class IdentityTests(QcaCase):
    args = ["identity", "ensure", "--external-id", "owner@example.test", "--name", "Owner"]

    def test_existing_normal_identity_does_not_post(self):
        self.fake.expect("GET", "/identities", page(identity()),
                         query={"external_id": "owner@example.test"})
        _, rows = self.cli(self.args)
        self.fake.done()
        self.assertIn(OWNER, list(values(rows)))
        self.assertEqual([call["method"] for call in self.fake.calls], ["GET"])

    def test_name_is_optional_when_ensuring_existing_identity(self):
        self.fake.expect("GET", "/identities", page(identity()),
                         query={"external_id": "owner@example.test"})
        _, rows = self.cli(["identity", "ensure", "--external-id", "owner@example.test"])
        self.fake.done()
        self.assertIn(OWNER, list(values(rows)))
        self.assertEqual(len(self.fake.calls), 1)

    def test_create_uses_bare_201_resource_and_minimal_body(self):
        self.fake.expect("GET", "/identities", page())
        self.fake.expect("POST", "/identities", identity(),
                         body={"external_id": "owner@example.test", "name": "Owner"}, status=201)
        _, rows = self.cli(self.args)
        self.fake.done()
        self.assertIn(OWNER, list(values(rows)))

    def test_disabled_duplicate_and_admin_matches_reject_without_post(self):
        candidates = ([identity(enabled=False)], [identity(), identity("idn_duplicate")],
                      [identity(identity_type="admin")])
        for matches in candidates:
            with self.subTest(matches=matches):
                fake = FakeHTTP(self).expect("GET", "/identities", page(*matches))
                self.cli(self.args, fake, success=False)
                fake.done()
                self.assertTrue(all(call["method"] == "GET" for call in fake.calls))

    def test_all_identity_pages_checked_even_after_a_match(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                fake = FakeHTTP(self).expect("GET", "/identities", page(identity(), more=True))
                final = page(identity("idn_duplicate")) if duplicate else page()
                fake.expect("GET", "/identities", final,
                            query={"external_id": "owner@example.test", "after_id": OWNER})
                self.cli(self.args, fake, success=not duplicate)
                fake.done()
                self.assertEqual(len(fake.calls), 2)

    def test_create_conflict_relists_without_post_retry(self):
        for found in (True, False):
            with self.subTest(found=found):
                failure = HTTPError("https://api.qoder.com/", 409, FAKE_PAT, {}, None)
                fake = FakeHTTP(self).expect("GET", "/identities", page())
                fake.expect("POST", "/identities", failure)
                fake.expect("GET", "/identities", page(identity()) if found else page(),
                            query={"external_id": "owner@example.test"})
                self.cli(self.args, fake, success=found)
                fake.done()
                self.assertEqual(sum(call["method"] == "POST" for call in fake.calls), 1)

    def test_unknown_create_outcome_reconciles_without_retry(self):
        for failure in (URLError(FAKE_PAT), {"unexpected": "missing identity id"}):
            with self.subTest(failure=type(failure).__name__):
                fake = FakeHTTP(self).expect("GET", "/identities", page())
                fake.expect("POST", "/identities", failure)
                fake.expect("GET", "/identities", page(identity()))
                self.cli(self.args, fake)
                fake.done()
                self.assertEqual(sum(call["method"] == "POST" for call in fake.calls), 1)


class VaultTests(QcaCase):
    def test_vault_list_filters_identity_and_redacts_credentials_metadata(self):
        secrets = ("fake-oauth-secret-never-output", "fake-metadata-secret-never-output")
        self.fake.expect("GET", "/vaults", page({"id": "vlt_one", "display_name": "Moomoo",
                         "metadata": {"private": secrets[1]}, "auth": {"token": FAKE_PAT}}),
                         query={"identity_id": OWNER})
        self.fake.expect("GET", "/vaults/vlt_one/credentials",
                         page({"id": "cred_one", "display_name": "",
                               "auth": {"access_token": secrets[0]},
                               "metadata": {"secret": secrets[1]}}),
                         query={"identity_id": OWNER})
        _, rows = self.cli(["vault", "list", "--identity", OWNER])
        self.fake.done()
        for secret in secrets:
            self.assertNotIn(secret, self.text)
        self.assertIn("vlt_one", list(values(rows)))
        self.assertIn("unknown", list(values(rows)))
        self.assertNotRegex(self.text.lower(), r'"(?:auth|metadata|access_token)"\s*:')

    def test_vault_and_credential_pagination_without_identity(self):
        self.fake.expect("GET", "/vaults", {
            **page({"id": "vlt_one", "display_name": "One"}, more=True), "next_page": "vlt_one"})
        self.fake.expect("GET", "/vaults/vlt_one/credentials", {
            **page({"id": "cred_one", "display_name": ""}, more=True), "next_page": "cred_one"})
        self.fake.expect("GET", "/vaults/vlt_one/credentials",
                         page({"id": "cred_two", "display_name": ""}), query={"page": "cred_one"})
        self.fake.expect("GET", "/vaults", page({"id": "vlt_two", "display_name": "Two"}),
                         query={"page": "vlt_one"})
        self.fake.expect("GET", "/vaults/vlt_two/credentials", page())
        _, rows = self.cli(["vault", "list"])
        self.fake.done()
        self.assertNotIn("identity_id", self.fake.calls[0]["query"])
        self.assertTrue({"vlt_one", "vlt_two"}.issubset(set(values(rows))))


class TemplateTests(QcaCase):
    def template(self, template_id, enabled=False):
        result = {"id": template_id, "model": "ultimate", "system": "unchanged system",
                  "tools": {"dangerous": {"enabled": False}}, "metadata": {"owner": "human"},
                  "created_at": "2026-11-19T00:00:00Z", "updated_at": "2026-11-19T00:00:00Z",
                  "vaults": {"vlt_old": {"enabled": False}}}
        if template_id == COORDINATOR:
            result["mcp_servers"] = []
            result["tools"] = [{"type": "agent_toolset_20260401",
                                "default_config": {"enabled": False, "permission_policy": {"type": "always_deny"}},
                                "enabled_tools": ["Read", "Glob", "Grep"],
                                "configs": [{"name": name, "enabled": True} for name in ("Read", "Glob", "Grep")]}]
        if enabled:
            result["vaults"]["vlt_new"] = {"enabled": True}
        return result

    def attach_steps(self, fake, template_id, *, mismatch=None):
        before = self.template(template_id)
        after = self.template(template_id, enabled=True)
        after.update(created_at="2026-11-20T00:00:00Z", updated_at="2026-11-20T00:00:00Z")
        fake.expect("GET", "/templates/" + template_id, before)
        fake.expect("POST", "/templates/" + template_id, after, body={"vaults": after["vaults"]})
        fake.expect("GET", "/templates/" + template_id, mismatch or after)

    def test_attach_defaults_all_four_templates_and_preserves_configuration(self):
        for template_id in (COORDINATOR, *CHILDREN):
            self.attach_steps(self.fake, template_id)
        self.cli(["template", "attach-vault", "--vault", "vlt_new"])
        self.fake.done()
        posts = [call for call in self.fake.calls if call["method"] == "POST"]
        self.assertEqual(len(posts), 4)
        self.assertEqual(posts[0]["path"], "/templates/" + COORDINATOR)
        self.assertTrue(all(set(call["body"]) == {"vaults"} for call in posts))

    def test_explicit_repeated_template_option_attaches_only_selected_children(self):
        for template_id in CHILDREN[:2]:
            self.attach_steps(self.fake, template_id)
        self.cli(["template", "attach-vault", "--vault", "vlt_new",
                  "--template", CHILDREN[0], "--template", CHILDREN[1]])
        self.fake.done()

    def test_unknown_template_rejects_before_any_http(self):
        self.cli(["template", "attach-vault", "--vault", "vlt_new",
                  "--template", COORDINATOR, "--template", "tmpl_unknown"], success=False)
        self.assertEqual(self.fake.calls, [])

    def test_explicit_coordinator_attachment_preserves_no_mcp_policy(self):
        self.attach_steps(self.fake, COORDINATOR)
        self.cli(["template", "attach-vault", "--vault", "vlt_new", "--template", COORDINATOR])
        self.fake.done()
        self.assertEqual(len(self.fake.calls), 3)

    def test_coordinator_mcp_server_refused_before_attachment_or_noop(self):
        for enabled in (False, True):
            with self.subTest(already_attached=enabled):
                self.fake = FakeHTTP(self)
                before = self.template(COORDINATOR, enabled=enabled)
                before["mcp_servers"] = [{"name": "moomoo", "type": "http"}]
                self.fake.expect("GET", "/templates/" + COORDINATOR, before)
                self.cli(["template", "attach-vault", "--vault", "vlt_new"], success=False)
                self.fake.done()
                self.assertEqual(len(self.fake.calls), 1)

    def test_coordinator_mcp_toolset_refused_even_without_server(self):
        before = self.template(COORDINATOR)
        before["tools"].append({"type": "mcp_toolset", "mcp_server_name": "moomoo"})
        self.fake.expect("GET", "/templates/" + COORDINATOR, before)
        self.cli(["template", "attach-vault", "--vault", "vlt_new"], success=False)
        self.fake.done()
        self.assertEqual(len(self.fake.calls), 1)

    def test_coordinator_moomoo_names_in_builtin_policy_refused(self):
        for field in ("enabled_tools", "configs"):
            with self.subTest(field=field):
                self.fake = FakeHTTP(self)
                before = self.template(COORDINATOR)
                if field == "enabled_tools":
                    before["tools"][0][field].append("mcp__moomoo__sim_trade_account_list")
                else:
                    before["tools"][0][field].append({"name": "quote_stock_quote", "enabled": True})
                self.fake.expect("GET", "/templates/" + COORDINATOR, before)
                self.cli(["template", "attach-vault", "--vault", "vlt_new"], success=False)
                self.fake.done()
                self.assertEqual(len(self.fake.calls), 1)

    def test_coordinator_missing_or_permissive_policy_refused(self):
        for variant in ("missing_servers", "missing_tools", "enabled_default", "allow_default"):
            with self.subTest(variant=variant):
                self.fake = FakeHTTP(self)
                before = self.template(COORDINATOR)
                if variant == "missing_servers":
                    del before["mcp_servers"]
                elif variant == "missing_tools":
                    del before["tools"]
                elif variant == "enabled_default":
                    before["tools"][0]["default_config"]["enabled"] = True
                else:
                    before["tools"][0]["default_config"]["permission_policy"] = {"type": "always_allow"}
                self.fake.expect("GET", "/templates/" + COORDINATOR, before)
                self.cli(["template", "attach-vault", "--vault", "vlt_new"], success=False)
                self.fake.done()
                self.assertEqual(len(self.fake.calls), 1)

    def test_coordinator_readback_mcp_change_stops_before_children(self):
        after = self.template(COORDINATOR, enabled=True)
        after["mcp_servers"] = [{"name": "moomoo"}]
        self.attach_steps(self.fake, COORDINATOR, mismatch=after)
        self.cli(["template", "attach-vault", "--vault", "vlt_new"], success=False)
        self.fake.done()
        self.assertEqual(len(self.fake.calls), 3)

    def test_already_enabled_vault_skips_post(self):
        self.fake.expect("GET", "/templates/" + CHILDREN[0], self.template(CHILDREN[0], enabled=True))
        self.cli(["template", "attach-vault", "--vault", "vlt_new", "--template", CHILDREN[0]])
        self.fake.done()
        self.assertEqual(len(self.fake.calls), 1)

    def test_readback_vault_or_other_configuration_mismatch_fails(self):
        for kind in ("vault", "model"):
            with self.subTest(kind=kind):
                after = self.template(CHILDREN[0], enabled=True)
                if kind == "vault":
                    after["vaults"]["vlt_old"]["enabled"] = True
                else:
                    after["model"] = "changed-model"
                fake = FakeHTTP(self)
                self.attach_steps(fake, CHILDREN[0], mismatch=after)
                self.cli(["template", "attach-vault", "--vault", "vlt_new",
                          "--template", CHILDREN[0]], fake, success=False)
                fake.done()


class SessionTests(QcaCase):
    def test_session_bare_create_text_blocks_and_paginated_idle_event(self):
        self.session_start()
        first = message("first part", "evt_part")
        self.fake.expect("GET", "/sessions/sess_one/events", page(first, more=True),
                         query={"order": "asc", "after_id": "evt_user"})
        final = message("final answer")
        final["content"].append({"type": "text", "text": "second block"})
        self.fake.expect("GET", "/sessions/sess_one/events", page(final, idle()),
                         query={"order": "asc", "after_id": "evt_part"})
        _, rows = self.cli(self.session_args())
        self.fake.done()
        self.assertIn("sess_one", list(values(rows)))
        self.assertIn("final answer", json.dumps(rows))
        self.assertIn("second block", json.dumps(rows))
        self.assertTrue(any("text" in row and "session_id" in row for row in rows))

    def test_initial_idle_and_thread_idle_are_not_completion(self):
        self.session_start()
        thread_idle = {"id": "evt_thread", "type": "session.thread_status_idle", "thread_id": "thread_child"}
        self.fake.expect("GET", "/sessions/sess_one/events", page(thread_idle),
                         query={"after_id": "evt_user"})
        self.fake.expect("GET", "/sessions/sess_one/events", page(message("done"), idle()),
                         query={"after_id": "evt_thread"})
        self.cli(self.session_args())
        self.fake.done()
        self.assertIn("done", self.text)

    def test_requires_action_is_surfaced_without_confirmation(self):
        self.session_start(status="idle")
        event = {"id": "evt_action", "type": "session.status_idle",
                 "stop_reason": {"type": "requires_action", "message": "Human approval required"}}
        self.fake.expect("GET", "/sessions/sess_one/events", page(event), query={"after_id": "evt_user"})
        self.cli(self.session_args(), success=None)
        self.fake.done()
        self.assertRegex(self.text.lower(), r"requires_action|human approval")
        self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_terminated_and_error_fail_without_resending(self):
        for status in ("terminated", "error"):
            with self.subTest(status=status):
                self.fake = FakeHTTP(self)
                self.session_start(status="terminated" if status == "terminated" else "idle")
                event_type = "session.status_terminated" if status == "terminated" else "session.error"
                self.fake.expect("GET", "/sessions/sess_one/events",
                                 page({"id": "evt_failure", "type": event_type,
                                       "error": "fake session failure"}))
                self.cli(self.session_args(), success=False)
                self.fake.done()
                self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_retrying_model_error_keeps_polling_without_resending(self):
        self.session_start()
        error = {"id": "evt_retry", "type": "session.error", "error": {
            "type": "model_request_failed_error", "retry_status": {"type": "retrying"},
            "message": "Model returned no usable text or tool calls."}}
        self.fake.expect("GET", "/sessions/sess_one/events", page(error),
                         query={"after_id": "evt_user"})
        self.fake.expect("GET", "/sessions/sess_one/events", page(error, message("done"), idle()),
                         query={"after_id": "evt_retry"})
        _, rows = self.cli(self.session_args())
        self.fake.done()
        errors = [row for row in rows if row.get("type") == "session.error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["error"], error["error"])
        self.assertEqual(rows[-1]["text"], "done")
        self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_retrying_error_does_not_reset_timeout(self):
        self.session_start()
        self.fake.expect("GET", "/sessions/sess_one/events", page({
            "id": "evt_retry", "type": "session.error", "error": {
                "retry_status": {"type": "retrying"}, "message": "Temporary failure"}}))
        self.fake.allow_get("/sessions/sess_one/events", page())
        _, rows = self.cli(self.session_args(timeout="2"), success=False)
        self.fake.done()
        self.assertEqual(rows[-1]["stop_reason"], "timeout")
        self.assertEqual(self.timer.now, 2)
        self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_exhausted_or_unknown_retry_status_fails_closed(self):
        for retry_status in ({"type": "exhausted"}, {"type": "unknown"}, None, "retrying"):
            with self.subTest(retry_status=retry_status):
                self.fake = FakeHTTP(self)
                self.session_start()
                self.fake.expect("GET", "/sessions/sess_one/events", page({
                    "id": "evt_error", "type": "session.error", "error": {
                        "retry_status": retry_status, "message": "Auth failed"}},
                    message("must not count as success"), idle()))
                _, rows = self.cli(self.session_args(), success=False)
                self.fake.done()
                self.assertEqual(rows[-1]["stop_reason"], "session.error")
                self.assertEqual(rows[-1]["text"], "")
                self.assertNotIn("Session failed or terminated", self.text)
                self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_retrying_error_after_global_stop_is_ambiguous(self):
        self.session_start()
        self.fake.expect("GET", "/sessions/sess_one/events", page(message("done"), idle(), {
            "id": "evt_retry", "type": "session.error", "error": {
                "retry_status": {"type": "retrying"}}}))
        _, rows = self.cli(self.session_args(), success=False)
        self.fake.done()
        self.assertEqual(rows[-1]["stop_reason"], "ambiguous_turn")

    def test_session_error_details_are_redacted(self):
        self.session_start()
        self.fake.expect("GET", "/sessions/sess_one/events", page({
            "id": "evt_error", "type": "session.error", "error": {
                "message": "Failed with " + FAKE_PAT,
                "access_token": "fake-oauth-secret-never-output",
                "retry_status": {"type": "exhausted"}}}))
        _, rows = self.cli(self.session_args(), success=False)
        self.fake.done()
        self.assertNotIn("fake-oauth-secret-never-output", self.text)
        error = next(row["error"] for row in rows if row.get("type") == "session.error")
        self.assertEqual(error["access_token"], "<REDACTED>")
        self.assertEqual(error["message"], "Failed with <REDACTED>")

    def test_timeout_uses_fake_clock_and_never_resends_message(self):
        self.session_start()
        self.fake.allow_get("/sessions/sess_one/events", page())
        self.cli(self.session_args(timeout="2"), success=False)
        self.fake.done()
        self.assertRegex(self.text.lower(), r"timeout|timed out")
        self.assertTrue(self.timer.sleeps)
        self.assertGreaterEqual(self.timer.now, 2)
        self.assertEqual(sum(call["method"] == "POST" for call in self.fake.calls), 2)

    def test_failed_message_submission_retains_created_session_id(self):
        self.fake.expect("POST", "/sessions", {"id": "sess_one"})
        self.fake.expect("POST", "/sessions/sess_one/events", URLError(FAKE_PAT))
        _, rows = self.cli(self.session_args(), success=False)
        self.fake.done()
        self.assertIn("sess_one", list(values(rows)))
        self.assertEqual(len(self.fake.calls), 2)

    def test_idle_without_agent_text_is_reported_not_invented(self):
        self.session_start()
        self.fake.expect("GET", "/sessions/sess_one/events", page(idle()))
        self.cli(self.session_args(), success=False)
        self.fake.done()
        self.assertRegex(self.text.lower(), r"text|message|empty")

    def test_unknown_stop_reason_is_not_silently_successful(self):
        self.session_start()
        event = idle()
        event["stop_reason"] = {"type": "undocumented_reason"}
        self.fake.expect("GET", "/sessions/sess_one/events", page(message("partial text"), event))
        self.cli(self.session_args(), success=False)
        self.fake.done()
        self.assertIn("undocumented_reason", self.text)

    def test_agent_text_echoing_environment_pat_is_redacted(self):
        self.session_start()
        self.fake.expect("GET", "/sessions/sess_one/events", page(message("echo " + FAKE_PAT), idle()))
        with patch.dict(os.environ, {"QODER_PAT": FAKE_PAT}, clear=True):
            _, rows = self.cli(self.session_args())
        self.fake.done()
        self.assertTrue(rows)


class ScheduleTests(QcaCase):
    def test_create_manual_requires_ids_and_string_initial_message(self):
        policy = {"type": "manual"}
        self.fake.expect("POST", "/schedules", {"id": "schd_test"},
                         body=self.schedule_body(policy), status=201)
        _, rows = self.cli(self.schedule_args(policy))
        self.fake.done()
        self.assertIn("schd_test", list(values(rows)))

    def test_five_field_cron_with_iana_timezone_is_accepted(self):
        policy = {"type": "cron", "expression": "30 9 * * 1-5", "timezone": "America/New_York"}
        self.fake.expect("POST", "/schedules", {"id": "schd_test"}, body=self.schedule_body(policy))
        self.cli(self.schedule_args(policy))
        self.fake.done()

    def test_once_interval_and_manual_optional_fields_preserve_documented_body(self):
        policies = [
            {"type": "once", "expression": "2099-11-20T09:00:00Z"},
            {"type": "once", "expression": "2099-11-20T09:00:00", "timezone": "America/New_York"},
            {"type": "interval", "expression": "PT15M"},
            {"type": "interval", "expression": "P1DT2H", "timezone": "UTC"},
            {"type": "manual", "expression": "", "timezone": "UTC"},
        ]
        for policy in policies:
            with self.subTest(policy=policy):
                fake = FakeHTTP(self).expect("POST", "/schedules", {"id": "sched_test"},
                                            body=self.schedule_body(policy))
                self.cli(self.schedule_args(policy), fake)
                fake.done()

    def test_invalid_once_and_interval_fail_before_http(self):
        for policy in (
            {"type": "once", "expression": "2099-11-20T09:00:00"},
            {"type": "once", "expression": "not-a-time"},
            {"type": "interval", "expression": "PT30S"},
            {"type": "interval", "expression": "PT"},
            {"type": "interval", "expression": "P1M"},
        ):
            with self.subTest(policy=policy):
                self.cli(self.schedule_args(policy), success=False)
                self.assertEqual(self.fake.calls, [])

    def test_start_and_stop_at_reject_unimplemented_even_dry_run(self):
        for field in ("start_at", "stop_at"):
            for dry in (False, True):
                with self.subTest(field=field, dry_run=dry):
                    policy = {"type": "manual", field: "2026-11-20T15:00:00Z"}
                    args = self.schedule_args(policy) + (["--dry-run"] if dry else [])
                    self.cli(args, success=False)
                    self.assertIn("UNIMPLEMENTED", self.text.upper())
                    self.assertEqual(self.fake.calls, [])

    def test_unknown_trigger_keys_six_field_cron_and_bad_timezone_reject(self):
        policies = ({"type": "manual", "surprise": True},
                    {"type": "cron", "expression": "0 30 9 * * 1-5", "timezone": "America/New_York"},
                    {"type": "cron", "expression": "30 9 * * 1-5", "timezone": "Not/AZone"})
        for policy in policies:
            with self.subTest(policy=policy):
                self.cli(self.schedule_args(policy), success=False)
                self.assertEqual(self.fake.calls, [])

    def test_schedule_list_identity_filter_and_all_pages(self):
        for owner in (None, OWNER):
            with self.subTest(owner=owner):
                fake = FakeHTTP(self).expect("GET", "/schedules", page({"id": "schd_one"}, more=True))
                fake.expect("GET", "/schedules", page({"id": "schd_two"}), query={"after_id": "schd_one"})
                _, rows = self.cli(["schedule", "list"] + (["--identity", owner] if owner else []), fake)
                fake.done()
                self.assertTrue({"schd_one", "schd_two"}.issubset(set(values(rows))))
                for call in fake.calls:
                    self.assertEqual(call["query"].get("identity_id"), [OWNER] if owner else None)

    def test_pause_unpause_run_now_use_bodyless_documented_paths(self):
        for action, endpoint in (("pause", "pause"), ("unpause", "unpause"), ("run-now", "run")):
            with self.subTest(action=action):
                fake = FakeHTTP(self).expect("POST", "/schedules/schd_test/" + endpoint,
                                            {"id": "srun_test" if action == "run-now" else "schd_test"},
                                            body=None)
                self.cli(["schedule", action, "schd_test"], fake)
                fake.done()

    def test_get_run_accepts_bare_resource_with_optional_identity_filter(self):
        for owner in (None, OWNER):
            with self.subTest(owner=owner):
                fake = FakeHTTP(self).expect("GET", "/schedule_runs/srun_test",
                                            {"id": "srun_test", "identity_id": OWNER, "status": "completed"})
                _, rows = self.cli(["runs", "get", "srun_test"] + (["--identity", owner] if owner else []), fake)
                fake.done()
                self.assertIn("srun_test", list(values(rows)))
                self.assertEqual(fake.calls[0]["query"].get("identity_id"), [OWNER] if owner else None)


class LedgerTests(QcaCase):
    def test_raw_quote_timestamp_import_derives_et_and_updates_snapshot(self):
        self.seed_logs()
        row = decision(session_date="2026-11-20", quote_ts_ms=1795188203574)
        del row["ts_et"]
        self.ledger_source(block(row))
        self.cli(self.ledger_args())
        self.fake.done()
        expected = {**row, "ts_et": "2026-11-20T10:23:23.574-05:00"}
        self.assertEqual(self.ledger_rows()[1:], [expected])
        self.assertEqual(self.state()["equity_as_of_et"], expected["ts_et"])
        self.assertIn("srun_one", self.state()["qca_imported_run_ids"])
        self.assert_legacy_state()

    def test_raw_quote_timestamp_is_authoritative_over_model_clock_time(self):
        row = decision(session_date="2026-11-20", quote_ts_ms=1795188203574,
                       ts_et="2026-11-20T17:03:23.574-05:00")
        parsed = qca.decisions_from_text(block(row))[0]
        self.assertEqual(parsed["ts_et"], "2026-11-20T10:23:23.574-05:00")
        self.assertEqual(parsed["quote_ts_ms"], row["quote_ts_ms"])

    def test_raw_quote_timestamp_uses_new_york_dst_and_milliseconds(self):
        cases = ((1, "-05:00"), (7, "-04:00"))
        for month, offset in cases:
            with self.subTest(month=month):
                instant = datetime(2026, month, 20, 15, 23, 23, 574000, tzinfo=timezone.utc)
                row = decision(session_date=f"2026-{month:02}-20",
                               quote_ts_ms=int(instant.timestamp() * 1000))
                del row["ts_et"]
                parsed = qca.decisions_from_text(block(row))[0]
                hour = "10" if month == 1 else "11"
                self.assertEqual(parsed["ts_et"], f"2026-{month:02}-20T{hour}:23:23.574{offset}")

    def test_raw_quote_timestamp_date_is_new_york_not_utc(self):
        stamp = int(datetime(2026, 11, 21, 2, tzinfo=timezone.utc).timestamp() * 1000)
        row = decision(session_date="2026-11-20", quote_ts_ms=stamp)
        del row["ts_et"]
        self.assertEqual(qca.decisions_from_text(block(row))[0]["ts_et"],
                         "2026-11-20T21:00:00.000-05:00")
        row["session_date"] = "2026-11-21"
        with self.assertRaises(qca.ClientError):
            qca.decisions_from_text(block(row))

    def test_invalid_raw_timestamp_or_date_rejects_entire_run_atomically(self):
        self.seed_logs()
        invalid = [decision(session_date="2026-11-20", quote_ts_ms=stamp)
                   for stamp in (None, True, 0, -1, 1795188203, 1795188203574.0,
                                 "1795188203574", 10 ** 100)]
        invalid.extend(decision(session_date=date, quote_ts_ms=1795188203574)
                       for date in (None, "2026-11-19", "2026-11-31", "20261120", 20261120))
        invalid.extend((decision(session_date="2026-11-20"),
                        decision(quote_ts_ms=1795188203574)))
        for row in invalid:
            with self.subTest(row=row):
                before = self.snapshot()
                fake = FakeHTTP(self)
                self.ledger_source(block(decision(cycle_id="valid_first"), row), fake=fake)
                self.cli(self.ledger_args(), fake, success=False)
                fake.done()
                self.assertEqual(before, self.snapshot())

    def test_raw_quote_without_equity_does_not_invent_an_equity_snapshot(self):
        self.seed_logs()
        row = decision(session_date="2026-11-20", quote_ts_ms=1795188203574)
        del row["ts_et"]
        del row["equity_after"]
        self.ledger_source(block(row))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual(self.ledger_rows()[1:], [{**row, "ts_et": "2026-11-20T10:23:23.574-05:00"}])
        self.assertNotIn("equity", self.state())
        self.assert_legacy_state()

    def test_import_preserves_legacy_updates_equity_and_checkpoints_run(self):
        original = self.seed_logs()
        row = decision()
        self.ledger_source(block(row))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertTrue((self.logs / "decision_log.jsonl").read_text().startswith(original))
        self.assertEqual(self.ledger_rows()[1:], [row])
        self.assertIn("srun_one", self.state()["qca_imported_run_ids"])
        self.assertIn(row["equity_after"], list(values(self.state())))
        self.assertIn(row["ts_et"], list(values(self.state())))
        self.assert_legacy_state()

    def test_multiple_schedules_paginated_terminal_runs_use_execution_sessions(self):
        self.seed_logs()
        for number, schedule_id in enumerate(("schd_one", "schd_two")):
            self.fake.expect("GET", "/schedules/" + schedule_id, self.schedule(schedule_id))
            runs = []
            for status in ("completed", "failed", "skipped"):
                run_id = "srun_" + str(number) + "_" + status
                runs.append({"id": run_id, "status": status, "schedule_id": schedule_id,
                             "identity_id": OWNER, "session_id": "sess_" + run_id,
                             "source_session_id": "sess_source_never_read"})
            self.fake.expect("GET", "/schedule_runs", page(runs[0], more=True),
                             query={"identity_id": OWNER, "schedule_id": schedule_id})
            # The implementation may stream each page or materialize all pages first.
            for run in runs:
                self.fake.allow_get("/schedule_runs/" + run["id"], run)
                self.fake.allow_get("/sessions/" + run["session_id"] + "/events",
                                    page(message(block(decision(cycle_id=run["id"])), "evt_" + run["id"])))
            self.fake.expect("GET", "/schedule_runs", page(*runs[1:]),
                             query={"identity_id": OWNER, "schedule_id": schedule_id,
                                    "after_id": runs[0]["id"]})
        self.cli(self.ledger_args("schd_one", "schd_two"))
        self.fake.done()
        self.assertEqual(len(self.ledger_rows()), 7)
        self.assertEqual(len(self.state()["qca_imported_run_ids"]), 6)
        self.assertFalse(any("sess_source" in call["path"] for call in self.fake.calls))

    def test_wrong_schedule_template_or_identity_rejects_before_runs(self):
        self.seed_logs()
        for changes in ({"template_id": CHILDREN[0]}, {"identity_id": "idn_other"}):
            with self.subTest(changes=changes):
                before = self.snapshot()
                fake = FakeHTTP(self).expect("GET", "/schedules/schd_one", self.schedule(**changes))
                self.cli(self.ledger_args(), fake, success=False)
                fake.done()
                self.assertEqual(before, self.snapshot())

    def test_reused_or_unknown_session_mode_refused_before_runs(self):
        self.seed_logs()
        for execution in ({"session_mode": "reuse_session"}, None, {}):
            with self.subTest(execution=execution):
                before = self.snapshot()
                fake = FakeHTTP(self).expect("GET", "/schedules/schd_one", self.schedule(execution=execution))
                self.cli(self.ledger_args(), fake, success=False)
                fake.done()
                self.assertIn("UNIMPLEMENTED", self.text)
                self.assertEqual(before, self.snapshot())

    def test_missing_run_scope_is_not_inferred_from_query(self):
        self.seed_logs()
        before = self.snapshot()
        run = {"id": "srun_one", "status": "completed", "session_id": "sess_execution"}
        self.fake.expect("GET", "/schedules/schd_one", self.schedule())
        self.fake.expect("GET", "/schedule_runs", page(run))
        self.fake.expect("GET", "/schedule_runs/srun_one", run)
        self.cli(self.ledger_args(), success=False)
        self.fake.done()
        self.assertEqual(before, self.snapshot())

    def test_followup_user_turn_cannot_replace_run_final_decisions(self):
        self.seed_logs()
        before = self.snapshot()
        run = {"id": "srun_one", "status": "completed", "session_id": "sess_execution",
               "identity_id": OWNER, "schedule_id": "schd_one"}
        self.fake.expect("GET", "/schedules/schd_one", self.schedule())
        self.fake.expect("GET", "/schedule_runs", page(run))
        self.fake.expect("GET", "/schedule_runs/srun_one", run)
        self.fake.expect("GET", "/sessions/sess_execution/events", page(
            {"id": "evt_user_one", "type": "user.message"}, message(block(decision())),
            {"id": "evt_user_two", "type": "user.message"}, message(block(decision(cycle_id="wrong")), "evt_wrong")))
        self.cli(self.ledger_args(), success=False)
        self.fake.done()
        self.assertEqual(before, self.snapshot())

    def test_state_write_failure_reconciles_append_without_duplicates(self):
        self.seed_logs()
        self.ledger_source(block(decision()))
        with patch.object(qca.os, "replace", side_effect=OSError("test-only checkpoint interruption")):
            self.cli(self.ledger_args(), success=False)
        self.fake.done()
        self.assertEqual(self.ledger_rows()[1:], [decision()])
        self.assertNotIn("qca_imported_run_ids", self.state())
        second = FakeHTTP(self)
        self.ledger_source(block(decision()), fake=second)
        self.cli(self.ledger_args(), second)
        second.done()
        self.assertEqual(self.ledger_rows()[1:], [decision()])
        self.assertIn("srun_one", self.state()["qca_imported_run_ids"])
        self.assertEqual(self.state()["equity"], decision()["equity_after"])

    def test_missing_execution_session_never_falls_back_to_source_session(self):
        self.seed_logs()
        before = self.snapshot()
        run = {"id": "srun_one", "status": "completed", "schedule_id": "schd_one",
               "identity_id": OWNER, "session_id": None, "source_session_id": "sess_source"}
        self.fake.expect("GET", "/schedules/schd_one", self.schedule())
        self.fake.expect("GET", "/schedule_runs", page(run))
        self.fake.allow_get("/schedule_runs/srun_one", run)
        self.cli(self.ledger_args(), success=None)
        self.fake.done()
        self.assertRegex(self.text.lower(), r"session|missing|skip")
        self.assertEqual(before, self.snapshot())
        self.assertFalse(any("/sessions/" in call["path"] for call in self.fake.calls))

    def test_dedupe_four_fields_across_ledger_and_within_block(self):
        known = decision()
        original = self.seed_logs(rows=[known])
        variants = [decision(cycle_id="cycle_two"), decision(symbol="US.TQQQ"),
                    decision(action="SKIP"), decision(order_id="paper_order_two")]
        self.ledger_source(block(known, known, *variants, variants[0]))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertTrue((self.logs / "decision_log.jsonl").read_text().startswith(original))
        self.assertEqual(self.ledger_rows()[2:], variants)
        self.assertIn("srun_one", self.state()["qca_imported_run_ids"])

    def test_fresh_invocation_skips_imported_run_without_fetching_events(self):
        self.seed_logs()
        run = self.ledger_source(block(decision()))
        self.cli(self.ledger_args())
        self.fake.done()
        before = self.snapshot()
        second = FakeHTTP(self).expect("GET", "/schedules/schd_one", self.schedule())
        second.expect("GET", "/schedule_runs", page(run))
        second.allow_get("/schedule_runs/srun_one", run)
        self.cli(self.ledger_args(), second)
        second.done()
        self.assertEqual(before, self.snapshot())
        self.assertFalse(any("/sessions/" in call["path"] for call in second.calls))

    def test_old_run_cannot_regress_equity_or_timestamp(self):
        self.seed_logs()
        newer = decision(equity_after=112345.67, ts_et="2026-11-20T10:00:00-05:00")
        self.ledger_source(block(newer))
        self.cli(self.ledger_args())
        self.fake.done()
        older = decision(cycle_id="cycle_old", equity_after=93456.78, ts_et="2026-11-19T16:00:00-05:00")
        second = FakeHTTP(self)
        self.ledger_source(block(older), run_id="srun_old", fake=second)
        self.cli(self.ledger_args(), second)
        second.done()
        observed = list(values(self.state()))
        self.assertIn(newer["equity_after"], observed)
        self.assertIn(newer["ts_et"], observed)
        self.assertNotIn(older["equity_after"], observed)
        self.assertNotIn(older["ts_et"], observed)
        self.assertEqual(self.ledger_rows()[1:], [newer, older])
        self.assert_legacy_state()

    def test_latest_equity_observation_wins_not_line_order(self):
        self.seed_logs()
        newest = decision(ts_et="2026-11-20T10:00:00-05:00", equity_after=112345.67)
        older = decision(cycle_id="cycle_old", ts_et="2026-11-20T09:00:00-05:00", equity_after=93456.78)
        self.ledger_source(block(newest, older))
        self.cli(self.ledger_args())
        self.fake.done()
        observed = list(values(self.state()))
        self.assertIn(newest["equity_after"], observed)
        self.assertIn(newest["ts_et"], observed)
        self.assertNotIn(older["equity_after"], observed)

    def test_mixed_valid_and_invalid_json_is_run_atomic(self):
        self.seed_logs()
        before = self.snapshot()
        text = BEGIN + "\n" + json.dumps(decision()) + "\n{not json}\n" + END
        self.ledger_source(text)
        self.cli(self.ledger_args(), success=None)
        self.fake.done()
        self.assertRegex(self.text.lower(), r"invalid|malformed|error|reject")
        self.assertEqual(before, self.snapshot())

    def test_missing_multiple_or_nonstandalone_delimiters_do_not_import(self):
        self.seed_logs()
        texts = ("No decisions were reported.", block(decision()) + "\n" + block(decision()),
                 "prefix " + block(decision()), block(decision()).replace(END, END + " suffix"),
                 BEGIN + "\n" + json.dumps(decision()))
        for text in texts:
            with self.subTest(text=text[:45]):
                before = self.snapshot()
                fake = FakeHTTP(self)
                self.ledger_source(text, fake=fake)
                self.cli(self.ledger_args(), fake, success=None)
                fake.done()
                self.assertRegex(self.text.lower(), r"block|delimiter|missing|invalid|error")
                self.assertEqual(before, self.snapshot())

    def test_invalid_naive_timestamps_and_nonfinite_equity_reject_entire_run(self):
        self.seed_logs()
        bad_rows = [decision(ts_et="not-a-date"), decision(ts_et="2026-11-20T09:00:00"),
                    decision(equity_after=float("nan")), decision(equity_after=float("inf")),
                    decision(equity_after="not-a-number")]
        for bad in bad_rows:
            with self.subTest(bad=bad):
                before = self.snapshot()
                fake = FakeHTTP(self)
                self.ledger_source(block(decision(cycle_id="valid_first"), bad), fake=fake)
                self.cli(self.ledger_args(), fake, success=None)
                fake.done()
                self.assertEqual(before, self.snapshot())
                self.assertRegex(self.text.lower(), r"invalid|finite|timestamp|error|reject")

    def test_empty_block_never_fabricates_equity_or_decisions(self):
        original = self.seed_logs()
        self.ledger_source(block())
        self.cli(self.ledger_args(), success=None)
        self.fake.done()
        self.assertEqual((self.logs / "decision_log.jsonl").read_text(), original)
        self.assert_legacy_state()
        new_values = set(values(self.state())) - set(values(self.legacy_state))
        self.assertFalse(any(isinstance(value, (float, int)) for value in new_values))

    def test_valid_decision_without_optional_equity_does_not_invent_snapshot(self):
        self.seed_logs()
        row = decision()
        del row["equity_after"]
        self.ledger_source(block(row))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual(self.ledger_rows()[1:], [row])
        self.assertIn("srun_one", self.state()["qca_imported_run_ids"])
        self.assert_legacy_state()
        added_values = set(values(self.state())) - set(values(self.legacy_state))
        self.assertFalse(any(isinstance(value, (float, int)) for value in added_values))

    def test_event_pages_import_only_agent_text_not_user_echoed_blocks(self):
        self.seed_logs()
        run = {"id": "srun_one", "schedule_id": "schd_one", "identity_id": OWNER,
               "status": "completed", "session_id": "sess_execution"}
        self.fake.expect("GET", "/schedules/schd_one", self.schedule())
        self.fake.expect("GET", "/schedule_runs", page(run),
                         query={"identity_id": OWNER, "schedule_id": "schd_one"})
        self.fake.allow_get("/schedule_runs/srun_one", run)
        user = {"id": "evt_user", "type": "user.message",
                "content": [{"type": "text", "text": block(decision(cycle_id="not_agent"))}]}
        self.fake.expect("GET", "/sessions/sess_execution/events", page(user, more=True),
                         query={"order": "asc"})
        row = decision()
        final = message(block(row))
        final["content"].insert(0, {"type": "image", "url": "https://invalid.test/not-fetched.png"})
        self.fake.expect("GET", "/sessions/sess_execution/events", page(final, idle()),
                         query={"order": "asc", "after_id": "evt_user"})
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual(self.ledger_rows()[1:], [row])

    def test_required_decision_keys_and_json_object_type(self):
        self.seed_logs()
        invalid = [[], "not an object", 42]
        for key in ("cycle_id", "symbol", "action", "order_id", "ts_et"):
            row = decision()
            del row[key]
            invalid.append(row)
        for row in invalid:
            with self.subTest(row=row):
                before = self.snapshot()
                fake = FakeHTTP(self)
                self.ledger_source(block(decision(cycle_id="valid_first"), row), fake=fake)
                self.cli(self.ledger_args(), fake, success=None)
                fake.done()
                self.assertEqual(before, self.snapshot())

    def test_running_and_pending_runs_do_not_import(self):
        self.seed_logs()
        before = self.snapshot()
        self.fake.expect("GET", "/schedules/schd_one", self.schedule())
        self.fake.expect("GET", "/schedule_runs", page(*[
            {"id": "srun_" + status, "status": status, "identity_id": OWNER,
             "schedule_id": "schd_one", "session_id": "sess_not_finished"}
            for status in ("pending", "running")]))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual(before, self.snapshot())

    def test_echoed_pat_is_never_written_to_ledger_or_state(self):
        self.seed_logs()
        before = self.snapshot()
        self.ledger_source(block(decision(auditor_reason="echo " + FAKE_PAT)))
        self.cli(self.ledger_args(), success=False)
        self.fake.done()
        self.assertEqual(before, self.snapshot())

    def test_duplicate_payload_cannot_update_state_with_an_unwritten_equity(self):
        existing = decision()
        original = self.seed_logs(rows=[existing])
        self.ledger_source(block(decision(ts_et="2026-11-20T15:45:00-05:00", equity_after=77777)))
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual((self.logs / "decision_log.jsonl").read_text(), original)
        self.assertEqual(self.state()["equity"], existing["equity_after"])
        self.assertEqual(self.state()["equity_as_of_et"], existing["ts_et"])

    def test_successful_duplicate_only_run_is_checkpointed_without_append(self):
        existing = decision()
        original = self.seed_logs(rows=[existing])
        self.ledger_source(block(existing), run_id="srun_old_duplicate")
        self.cli(self.ledger_args())
        self.fake.done()
        self.assertEqual((self.logs / "decision_log.jsonl").read_text(), original)
        self.assertIn("srun_old_duplicate", self.state()["qca_imported_run_ids"])


class DryRunTests(QcaCase):
    def test_all_writes_support_root_and_leaf_dry_run_without_auth_http_or_mutation(self):
        self.seed_logs()
        commands = [IdentityTests.args,
                    ["template", "attach-vault", "--vault", "vlt_new"],
                    self.session_args(), self.schedule_args(),
                    ["schedule", "pause", "schd_test"], ["schedule", "unpause", "schd_test"],
                    ["schedule", "run-now", "schd_test"], self.ledger_args()]
        before = self.snapshot()
        with patch.object(qca, "load_token", side_effect=AssertionError("Dry run must not load credentials")):
            for command in commands:
                for root_flag in (True, False):
                    with self.subTest(command=command[:2], root_flag=root_flag):
                        argv = ["--dry-run", *command] if root_flag else [*command, "--dry-run"]
                        _, rows = self.cli(argv)
                        self.assertTrue(rows)
                        self.assertEqual(self.fake.calls, [])
                        self.assertEqual(before, self.snapshot())

    def test_attach_dry_run_describes_merge_not_unsafe_complete_replacement(self):
        _, rows = self.cli(["template", "attach-vault", "--vault", "vlt_new", "--dry-run"])
        self.assertEqual(self.fake.calls, [])
        self.assertRegex(self.text.lower(), r"defer|merge|preserv|read.*current")
        for row in rows:
            body = row.get("body")
            if isinstance(body, dict) and body.get("vaults") == {"vlt_new": {"enabled": True}}:
                # Unknown current vaults must not be presented as a complete POST body.
                self.assertRegex(json.dumps(row).lower(), r"defer|placeholder|incomplete|merge")


class StandaloneLedgerTests(QcaCase):
    def source(self, text, **changes):
        session = {"id": "sess_production", "identity_id": OWNER, "template": {"id": COORDINATOR},
                   "source_type": "api", "status": "idle"}
        session.update(changes)
        self.fake.allow_get("/sessions/sess_production", session)
        self.fake.allow_get("/sessions/sess_production/events", page(
            {"id": "evt_user", "type": "user.message"}, message(text), idle()))
        return qca.Client(FAKE_PAT, transport=self.fake, output=io.StringIO())

    def test_import_preserves_legacy_and_deduplicates_session(self):
        original = self.seed_logs()
        client = self.source(block(decision(action="BUY", order_id="paper_order")))
        self.assertEqual(qca.import_session_ledger(client, "sess_production", OWNER, self.root), 0)
        self.assertTrue((self.logs / "decision_log.jsonl").read_text().startswith(original))
        self.assertEqual(len(self.ledger_rows()), 2)
        self.assert_legacy_state()
        self.assertEqual(self.state()["equity"], 101234.5)
        before = self.snapshot()
        qca.import_session_ledger(client, "sess_production", OWNER, self.root)
        self.assertEqual(self.snapshot(), before)

    def test_bad_scope_or_nonidle_does_not_write(self):
        self.seed_logs()
        before = self.snapshot()
        for changes in ({"identity_id": "idn_other"}, {"template": {"id": "tmpl_other"}},
                        {"source_type": "schedule"}, {"status": "running"}):
            with self.subTest(changes=changes):
                client = self.source(block(decision()), **changes)
                with self.assertRaises(qca.ClientError):
                    qca.import_session_ledger(client, "sess_production", OWNER, self.root)
                self.assertEqual(self.snapshot(), before)

    def test_malformed_block_does_not_write(self):
        self.seed_logs()
        before = self.snapshot()
        client = self.source(block(decision()) + "\n" + BEGIN)
        with self.assertRaises(qca.ClientError):
            qca.import_session_ledger(client, "sess_production", OWNER, self.root)
        self.assertEqual(self.snapshot(), before)

    def test_appended_record_repairs_missing_checkpoint(self):
        record = decision(action="BUY", order_id="paper_order")
        self.seed_logs(rows=[record])
        client = self.source(block(record))
        qca.import_session_ledger(client, "sess_production", OWNER, self.root)
        self.assertEqual(len(self.ledger_rows()), 2)
        self.assertEqual(self.state()["equity"], record["equity_after"])
        self.assertEqual(self.state()["qca_imported_session_ids"], ["sess_production"])

    def test_missing_equity_does_not_invent_observation(self):
        self.seed_logs(state={"equity": 100000})
        client = self.source(block(decision(equity_after=None)))
        qca.import_session_ledger(client, "sess_production", OWNER, self.root)
        self.assertEqual(self.state()["equity"], 100000)
        self.assertNotIn("equity_as_of_et", self.state())

    def test_dry_run_has_no_network_or_writes(self):
        self.seed_logs()
        before = self.snapshot()
        client = qca.Client(dry_run=True, transport=self.fake, output=io.StringIO())
        qca.import_session_ledger(client, "sess_production", OWNER, self.root)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
