import argparse
import fcntl
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://api.qoder.com/api/v1/forward"
COORDINATOR = "tmpl_2fa348ebeaf9167fd2e125c4"
CHILDREN = (
    "tmpl_8f7fcb9f8a5dcb66f5ed39f4",
    "tmpl_2926c2a70e0c237f830318f2",
    "tmpl_e2a6d7cd572743c35a9df9d3",
)
ENVIRONMENT = "env_00vzie5x85jwh479vzqw"


class ClientError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def reject_constant(value):
    raise ClientError("Non-finite JSON numbers are not accepted")


def finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        reject_constant(value)
    return result


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ClientError("Duplicate JSON object keys are not accepted")
        result[key] = value
    return result


def decode_json(text):
    try:
        return json.loads(text, parse_constant=reject_constant, parse_float=finite_float,
                          object_pairs_hook=unique_object)
    except (ValueError, UnicodeError, TypeError, RecursionError, OverflowError):
        raise ClientError("Invalid JSON") from None


def resource_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ClientError("Invalid resource ID")
    return value


def load_token(root=ROOT, environ=None):
    environ = os.environ if environ is None else environ
    token = environ.get("QODER_PAT")
    if not token:
        path = Path(root) / ".env"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                key, sep, value = line.strip().partition("=")
                if sep and key.strip() == "QODER_PAT":
                    token = value.strip()
                    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
                        token = token[1:-1]
                    break
    if not token or any(char.isspace() for char in token):
        raise ClientError("Set QODER_PAT in the environment or the project's .env file")
    return token


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ClientError("HTTP redirects are refused; the authenticated API origin is fixed")


class Client:
    def __init__(self, token=None, *, dry_run=False, transport=None, output=None):
        self.token = token
        self.dry_run = dry_run
        self.transport = transport or build_opener(NoRedirect()).open
        self.output = output or sys.stdout

    def sanitize(self, value):
        if isinstance(value, str):
            return value.replace(self.token, "<REDACTED>") if self.token else value
        if isinstance(value, list):
            return [self.sanitize(item) for item in value]
        if isinstance(value, dict):
            sensitive = {"authorization", "access_token", "refresh_token", "token", "pat",
                         "qoder_pat", "password", "secret", "auth", "authentication"}
            return {self.sanitize(key): ("<REDACTED>" if key.lower() in sensitive
                                        else self.sanitize(item))
                    for key, item in value.items()}
        return value

    def emit(self, value):
        print(json.dumps(self.sanitize(value), ensure_ascii=False, allow_nan=False),
              file=self.output)

    def preview(self, method, path, body=None, query=None, *, idempotency_key=None, **details):
        url = BASE_URL + path
        if query:
            # Redact before URL encoding as well as before JSON encoding.
            url += "?" + urlencode({k: self.sanitize(v) for k, v in query.items()
                                    if v is not None})
        headers = {"Authorization": "Bearer <REDACTED>", "Content-Type": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = resource_id(idempotency_key)
        self.emit({"method": method, "url": url, "body": body, "headers": headers, **details})

    def request(self, method, path, body=None, query=None, idempotency_key=None):
        if (not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_/-]+", path)
                or "//" in path):
            raise ClientError("Invalid API path")
        if self.dry_run:
            self.preview(method, path, body, query, idempotency_key=idempotency_key)
            return None
        if not self.token:
            raise ClientError("Authentication token is required")
        url = BASE_URL + path
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = resource_id(idempotency_key)
        try:
            data = None if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
            request = Request(url, data=data, method=method, headers=headers)
            with self.transport(request, timeout=30) as response:
                status = getattr(response, "status", None)
                if isinstance(status, int) and not 200 <= status < 300:
                    raise ClientError(f"Forward HTTP {status}; request was not retried", status)
                result = decode_json(response.read())
        except HTTPError as exc:
            raise ClientError(f"Forward HTTP {exc.code}; request was not retried", exc.code) from None
        except ClientError:
            raise
        except Exception:
            # Transport exceptions and error bodies can contain credentials or user data.
            raise ClientError("Forward transport failed; request was not retried") from None
        if not isinstance(result, dict):
            raise ClientError("Expected a JSON object from Forward")
        return result

    def pages(self, path, query=None, *, cursor="after_id"):
        if cursor not in ("after_id", "page"):
            raise ClientError("Unsupported pagination cursor")
        query = dict(query or {})
        query.setdefault("limit", 100)
        if path in ("/templates", "/schedules", "/schedule_runs"):
            query.setdefault("order", "asc")
        cursors = {query[cursor]} if query.get(cursor) is not None else set()
        while True:
            page = self.request("GET", path, query=query)
            if self.dry_run:
                return
            if not isinstance(page.get("data"), list) or not isinstance(page.get("has_more"), bool):
                raise ClientError("Invalid Forward pagination envelope")
            items = page["data"]
            if any(not isinstance(item, dict) for item in items):
                raise ClientError("Invalid resource in Forward list")
            next_cursor = None
            if page["has_more"]:
                next_cursor = resource_id(page.get("last_id"))
                if cursor == "page" and page.get("next_page") != next_cursor:
                    raise ClientError("Invalid Vault next_page cursor")
                if next_cursor in cursors or not items:
                    raise ClientError("Forward pagination did not advance")
                cursors.add(next_cursor)
            yield from items
            if not page["has_more"]:
                return
            query.pop("before_id", None)
            query[cursor] = next_cursor


def checked_resource(value, expected_id=None):
    if not isinstance(value, dict):
        raise ClientError("Malformed Forward resource")
    actual_id = resource_id(value.get("id"))
    if expected_id is not None and actual_id != expected_id:
        raise ClientError("Forward returned a different resource ID")
    return value


def identity_id(value):
    value = resource_id(value)
    if not value.startswith("idn_"):
        raise ClientError("A real idn_ business Identity ID is required")
    return value


def usable_identity(value, external_id):
    checked_resource(value)
    identity_id(value["id"])
    if value.get("external_id") != external_id:
        raise ClientError("Identity external_id did not match")
    if value.get("enabled") is not True or value.get("identity_type") != "normal":
        raise ClientError("Identity must be enabled and normal, not disabled or admin")
    return value


def find_identity(client, external_id):
    matches = []
    for item in client.pages("/identities", {"external_id": external_id, "limit": 100}):
        checked_resource(item)
        identity_id(item["id"])
        if (not isinstance(item.get("external_id"), str)
                or not isinstance(item.get("enabled"), bool)
                or item.get("identity_type") not in ("normal", "admin")):
            raise ClientError("Malformed Identity list")
        if item["external_id"] == external_id:
            matches.append(item)
    if len(matches) > 1:
        raise ClientError("Ambiguous Identity external_id; no Identity was created")
    return usable_identity(matches[0], external_id) if matches else None


def ensure_identity(client, args):
    body = {"external_id": args.external_id, "name": args.name or args.external_id}
    if client.dry_run:
        client.preview("GET", "/identities", query={"external_id": args.external_id, "limit": 100},
                       deferred="Drain after_id pages; require one enabled normal exact match or absence")
        client.preview("POST", "/identities", body,
                       conditional="Only after complete lookup establishes absence; never retry POST")
        return 0
    found = find_identity(client, args.external_id)
    if found:
        client.emit({"id": found["id"], "created": False})
        return 0
    try:
        created = usable_identity(client.request("POST", "/identities", body), args.external_id)
    except ClientError as exc:
        if exc.status is not None and exc.status not in (408, 409, 429) and exc.status < 500:
            raise
        # A lost response can mean the POST succeeded. Reconcile without submitting again.
        found = find_identity(client, args.external_id)
        if not found:
            raise ClientError("Identity creation is unresolved after reconciliation; POST was not retried") from None
        client.emit({"id": found["id"], "created": False, "reconciled": True})
        return 0
    client.emit({"id": created["id"], "created": True})
    return 0


def vault_summary(value):
    checked_resource(value)
    name = value.get("display_name", "")
    if name is None:
        name = ""
    if not isinstance(name, str):
        raise ClientError("Malformed Vault display name")
    return {"id": value["id"], "name": name, "status": "unknown"}


def list_vaults(client, args):
    query = {"identity_id": args.identity, "limit": 100}
    if client.dry_run:
        client.preview("GET", "/vaults", query=query, deferred="Drain page/next_page pagination")
        client.preview("GET", "/vaults/{returned_vault_id}/credentials", query=query,
                       deferred="For each returned Vault; drain page/next_page pagination")
        return 0
    for vault in client.pages("/vaults", query, cursor="page"):
        client.emit(vault_summary(vault))
        for credential in client.pages(f"/vaults/{vault['id']}/credentials", query, cursor="page"):
            client.emit(vault_summary(credential))
    return 0


def verify_coordinator_isolation(template):
    if template.get("id") != COORDINATOR:
        return
    if template.get("mcp_servers") != []:
        raise ClientError("Coordinator must have an empty MCP server list")
    toolsets = template.get("tools")
    if not isinstance(toolsets, list):
        raise ClientError("Coordinator tool policy must be explicit")
    allowed = ("Read", "Glob", "Grep")
    for toolset in toolsets:
        if (not isinstance(toolset, dict) or toolset.get("type") != "agent_toolset_20260401"
                or toolset.get("mcp_server_name")):
            raise ClientError("Coordinator must not have MCP or custom toolsets")
        default = toolset.get("default_config")
        if (not isinstance(default, dict) or default.get("enabled") is not False
                or default.get("permission_policy") != {"type": "always_deny"}):
            raise ClientError("Coordinator unlisted tools must remain disabled and denied")
        enabled = toolset.get("enabled_tools")
        configs = toolset.get("configs")
        if (not isinstance(enabled, list) or any(name not in allowed for name in enabled)
                or not isinstance(configs, list)
                or any(not isinstance(config, dict)
                       or (config.get("enabled") is not False and config.get("name") not in allowed)
                       for config in configs)):
            raise ClientError("Coordinator may enable only Read, Glob and Grep; no moomoo tools")


def attach_vault(client, args):
    known_templates = (COORDINATOR, *CHILDREN)
    templates = list(dict.fromkeys(args.template or known_templates))
    if any(item not in known_templates for item in templates):
        raise ClientError("Vault attachment permits only the four known templates")
    for template_id in templates:
        path = f"/templates/{template_id}"
        if client.dry_run:
            client.preview("GET", path)
            client.preview("POST", path, body=None,
                           conditional="Only if the selected binding is not already enabled",
                           deferred="Body requires the complete preread vaults map; preserve every other binding",
                           selected_binding={args.vault: {"enabled": True}})
            client.preview("GET", path, deferred="Verify bindings and all other configuration unchanged; Coordinator must have no MCP servers or moomoo tools before and after attachment")
            continue
        before = checked_resource(client.request("GET", path), template_id)
        verify_coordinator_isolation(before)
        old_vaults = before.get("vaults")
        if old_vaults is None:
            old_vaults = {}
        if not isinstance(old_vaults, dict) or any(not isinstance(v, dict) for v in old_vaults.values()):
            raise ClientError("Malformed template vaults map; no update submitted")
        if old_vaults.get(args.vault, {}).get("enabled") is True:
            client.emit({"id": template_id, "changed": False, "verified": True})
            continue
        vaults = dict(old_vaults)
        vaults[args.vault] = {"enabled": True}
        client.request("POST", path, {"vaults": vaults})
        after = checked_resource(client.request("GET", path), template_id)
        verify_coordinator_isolation(after)
        expected = {**before, "vaults": vaults}
        ignored = {"created_at", "updated_at"}
        if (json.dumps({k: v for k, v in expected.items() if k not in ignored}, sort_keys=True)
                != json.dumps({k: v for k, v in after.items() if k not in ignored}, sort_keys=True)):
            raise ClientError("Template verification failed: bindings or other configuration changed")
        client.emit({"id": template_id, "changed": True, "verified": True})
    return 0


def event_text(event):
    content = event.get("content")
    if not isinstance(content, list):
        raise ClientError("Agent message has no text-block content")
    texts = []
    for block in content:
        if not isinstance(block, dict):
            raise ClientError("Malformed agent message content")
        if block.get("type") == "text":
            if not isinstance(block.get("text"), str):
                raise ClientError("Malformed agent text block")
            texts.append(block["text"])
    return "\n".join(texts)


def session_result(client, session_id, last_message, reason, error=None):
    result = {"session_id": session_id, "text": last_message[1] if last_message else "",
              "last_message_event_id": last_message[0] if last_message else None,
              "stop_reason": reason,
              "final_message_convention": "Last agent.message before the global turn stop; not an approval"}
    if error:
        result["error"] = error
    client.emit(result)
    return 1 if error else 0


def run_session(client, args, sleep, clock):
    body = {"identity_id": args.identity, "template_id": args.template}
    events_body = {"events": [{"type": "user.message", "content": [{"type": "text", "text": args.message}]}]}
    if client.dry_run:
        client.preview("POST", "/sessions", body)
        client.preview("POST", "/sessions/{returned_session_id}/events", events_body,
                       deferred="Use returned Session ID; save the returned user Event ID; do not retry")
        client.preview("GET", "/sessions/{returned_session_id}/events",
                       query={"after_id": "{returned_user_event_id}", "order": "asc", "limit": 100},
                       deferred="Drain pages and poll for a global stop after this message within the timeout")
        return 0
    session = checked_resource(client.request("POST", "/sessions", body))
    session_id = session["id"]
    client.emit({"session_id": session_id, "status": "created"})
    path = f"/sessions/{session_id}/events"
    sent = client.request("POST", path, events_body)
    data = sent.get("data")
    if (not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict)
            or data[0].get("type") != "user.message"):
        return session_result(client, session_id, None, "ambiguous_submission",
                              "No unique returned user Event ID; message was not resent")
    sent_id = resource_id(data[0].get("id"))
    after_id = sent_id
    seen = {sent_id}
    deadline = clock() + args.timeout
    last_message = None
    while clock() < deadline:
        stop = None
        for event in client.pages(path, {"after_id": after_id, "order": "asc", "limit": 100}):
            if clock() >= deadline:
                return session_result(client, session_id, last_message, "timeout", "Timed out; message was not resent")
            event_id = resource_id(event.get("id"))
            if event_id in seen:
                continue
            seen.add(event_id)
            after_id = event_id
            kind = event.get("type")
            if not isinstance(kind, str):
                raise ClientError("Malformed Session event type")
            if stop is not None and stop[1] is not None:
                continue
            if kind == "user.message":
                return session_result(client, session_id, last_message, "ambiguous_turn",
                                      "Another user message appeared during the turn")
            if kind == "agent.message":
                if stop is not None:
                    return session_result(client, session_id, last_message, "ambiguous_turn",
                                          "Agent message followed the global turn stop")
                last_message = (event_id, event_text(event))
            elif kind == "session.status_running":
                if stop is not None:
                    stop = ("ambiguous_turn", "Session resumed after the global turn stop")
            elif kind == "session.error":
                error = event.get("error")
                retry_status = error.get("retry_status") if isinstance(error, dict) else None
                client.emit({"session_id": session_id, "event_id": event_id,
                             "type": kind, "error": error})
                if isinstance(retry_status, dict) and retry_status.get("type") == "retrying":
                    if stop is not None:
                        stop = ("ambiguous_turn", "Session retry followed the global turn stop")
                else:
                    stop = (kind, "Session error observed; runtime termination is not established")
            elif kind == "session.status_terminated":
                stop = (kind, "Session terminated")
            elif kind == "session.status_idle":
                raw_reason = event.get("stop_reason")
                reason = raw_reason.get("type", "unknown") if isinstance(raw_reason, dict) else raw_reason
                if reason == "requires_action":
                    stop = (raw_reason, "Session requires action; no approval is implied")
                elif reason not in (None, "end_turn"):
                    stop = (raw_reason, "Unknown stop reason; no approval is implied")
                else:
                    stop = (raw_reason, None)
                # Only global events after sent_id count, never the Session's initial idle status.
        if stop is not None:
            reason, error = stop
            if not last_message or not last_message[1].strip():
                error = error or "Global stop has no final agent text"
            return session_result(client, session_id, last_message, reason, error)
        remaining = deadline - clock()
        if remaining > 0:
            sleep(min(args.poll_interval, remaining))
    return session_result(client, session_id, last_message, "timeout", "Timed out; message was not resent")


def validate_cron(expression):
    if not isinstance(expression, str) or len(expression.split()) != 5:
        raise ClientError("Cron requires exactly five fields")
    for field, (low, high) in zip(expression.split(), ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))):
        for term in field.split(","):
            match = re.fullmatch(r"(\*|\d+(?:-\d+)?)(?:/(\d+))?", term)
            if not match:
                raise ClientError("Unsupported cron syntax; use numeric five-field cron")
            base, step = match.groups()
            if step is not None and not 1 <= int(step) <= high - low + 1:
                raise ClientError("Invalid cron step")
            if base != "*":
                bounds = [int(part) for part in base.split("-")]
                if any(not low <= value <= high for value in bounds) or bounds[0] > bounds[-1]:
                    raise ClientError("Cron field is outside its valid range")


def trigger_policy(text):
    policy = decode_json(text)
    if not isinstance(policy, dict):
        raise ClientError("trigger-policy must be a JSON object")
    if {"start_at", "stop_at"} & policy.keys():
        raise ClientError("UNIMPLEMENTED: start_at/stop_at request support is contradictory; no schedule submitted")
    if policy.keys() - {"type", "expression", "timezone"}:
        raise ClientError("Unknown trigger-policy field")
    kind, expression, zone = policy.get("type"), policy.get("expression"), policy.get("timezone")
    if "timezone" in policy:
        if not isinstance(zone, str) or not zone:
            raise ClientError("Timezone must be an explicit IANA name")
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ClientError("Timezone is not a known IANA timezone") from None
    if kind == "manual":
        if "expression" in policy and expression != "":
            raise ClientError("Manual expression must be omitted or empty")
    elif kind == "cron":
        validate_cron(expression)
        if zone is None:
            raise ClientError("Cron requires an explicit IANA timezone")
    elif kind == "once":
        if not isinstance(expression, str) or "T" not in expression:
            raise ClientError("Once requires an ISO 8601 time")
        try:
            target = datetime.fromisoformat(expression.replace("Z", "+00:00"))
        except ValueError:
            raise ClientError("Once requires an ISO 8601 time") from None
        if target.utcoffset() is None and zone is None:
            raise ClientError("Once without an offset requires an IANA timezone")
    elif kind == "interval":
        if not isinstance(expression, str):
            raise ClientError("Interval requires an ISO 8601 duration")
        number = r"(\d+(?:\.\d+)?)"
        match = re.fullmatch(r"P(?:" + number + r"D)?(?:T(?:" + number + r"H)?(?:"
                             + number + r"M)?(?:" + number + r"S)?)?", expression)
        if not match or not any(match.groups()) or expression.endswith("T"):
            raise ClientError("UNIMPLEMENTED: interval supports fixed day/hour/minute/second durations only")
        seconds = sum(float(value or 0) * factor for value, factor in zip(match.groups(), (86400, 3600, 60, 1)))
        if not math.isfinite(seconds) or seconds < 60:
            raise ClientError("Interval must be finite and at least one minute")
    else:
        raise ClientError("Unknown trigger-policy type")
    return policy


def safe_summary(value, fields):
    checked_resource(value)
    result = {"id": value["id"]}
    for key in fields:
        if key in value:
            item = value[key]
            if item is not None and not isinstance(item, (str, bool, int, float)):
                raise ClientError("Malformed resource summary field")
            result[key] = item
    return result


SCHEDULE_FIELDS = ("name", "identity_id", "template_id", "environment_id", "status", "paused", "created_at", "updated_at")
RUN_FIELDS = ("schedule_id", "identity_id", "status", "session_id", "created_at", "started_at", "completed_at")


def schedules(client, args):
    if args.operation == "create":
        body = {"identity_id": args.identity, "template_id": args.template, "environment_id": args.environment,
                "name": args.name, "initial_events": [{"type": "user.message", "content": args.message}],
                "trigger_policy": args.policy}
        result = client.request("POST", "/schedules", body)
    elif args.operation == "list":
        for value in client.pages("/schedules", {"identity_id": args.identity, "order": "asc", "limit": 100}):
            client.emit(safe_summary(value, SCHEDULE_FIELDS))
        return 0
    else:
        suffix = "run" if args.operation == "run-now" else args.operation
        result = client.request("POST", f"/schedules/{args.schedule_id}/{suffix}")
    if not client.dry_run:
        client.emit(safe_summary(result, RUN_FIELDS if args.operation == "run-now" else SCHEDULE_FIELDS))
    return 0


def aware_time(value):
    if not isinstance(value, str):
        raise ClientError("Decision timestamp must be timezone-aware")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ClientError("Decision timestamp must be timezone-aware") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ClientError("Decision timestamp must be timezone-aware")
    return parsed


def decision_key(record):
    if not isinstance(record, dict) or not {"cycle_id", "symbol", "action", "order_id"} <= record.keys():
        raise ClientError("Decision is missing required keys")
    if not isinstance(record["cycle_id"], str) or not record["cycle_id"].strip():
        raise ClientError("Invalid decision cycle_id")
    if not isinstance(record["action"], str) or not record["action"].strip():
        raise ClientError("Invalid decision action")
    if record["symbol"] is not None and not isinstance(record["symbol"], str):
        raise ClientError("Invalid decision symbol")
    if record["order_id"] is not None and (not isinstance(record["order_id"], (str, int))
                                           or isinstance(record["order_id"], bool)):
        raise ClientError("Invalid decision order_id")
    return tuple(record[key] for key in ("cycle_id", "symbol", "action", "order_id"))


def equity_observation(record):
    value = record.get("equity_after")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ClientError("Decision equity_after must be finite and nonnegative")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ClientError("Decision equity_after must be finite and nonnegative")
    return aware_time(record.get("ts_et")), value, record["ts_et"]


def decisions_from_text(text):
    begin, end = "DECISIONS_JSONL_BEGIN", "DECISIONS_JSONL_END"
    if text.count(begin) != 1 or text.count(end) != 1:
        raise ClientError("Expected exactly one standalone decision block")
    lines = text.splitlines()
    if begin not in lines or end not in lines or lines.index(begin) >= lines.index(end):
        raise ClientError("Expected exactly one standalone decision block")
    block = lines[lines.index(begin) + 1:lines.index(end)]
    if not block:
        raise ClientError("Decision block is empty")
    records = []
    for line in block:
        record = decode_json(line)
        decision_key(record)
        if "quote_ts_ms" in record or "session_date" in record:
            stamp = record.get("quote_ts_ms")
            if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0:
                raise ClientError("Decision quote_ts_ms must be a positive integer in milliseconds")
            seconds, millis = divmod(stamp, 1000)
            try:
                quoted = datetime.fromtimestamp(seconds, timezone.utc).replace(
                    microsecond=millis * 1000).astimezone(ZoneInfo("America/New_York"))
            except (ValueError, OverflowError, OSError):
                raise ClientError("Decision quote_ts_ms is outside the supported timestamp range") from None
            if record.get("session_date") != quoted.date().isoformat():
                raise ClientError("Decision session_date does not match the New York quote date")
            record["ts_et"] = quoted.isoformat(timespec="milliseconds")
        aware_time(record.get("ts_et"))
        equity_observation(record)
        records.append(record)
    return records


def run_decisions(client, session_id):
    if not isinstance(session_id, str) or not session_id:
        raise ClientError("Run is missing its execution session_id; source_session_id is not a fallback")
    last_text = None
    user_messages = 0
    seen = set()
    for event in client.pages(f"/sessions/{resource_id(session_id)}/events", {"limit": 100, "order": "asc"}):
        event_id = resource_id(event.get("id"))
        if event_id in seen:
            continue
        seen.add(event_id)
        if event.get("type") == "user.message":
            user_messages += 1
            if user_messages > 1:
                raise ClientError("Run Session has multiple user turns; final decision attribution is ambiguous")
        if event.get("type") == "agent.message":
            last_text = event_text(event)
    if last_text is None or not last_text.strip():
        raise ClientError("Run has no final agent text")
    records = decisions_from_text(last_text)
    if any(client.sanitize(record) != record for record in records):
        raise ClientError("Decision block contains sensitive data; not imported")
    return records


def atomic_state(path, state):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".qca-state-", delete=False) as handle:
            temporary = handle.name
            json.dump(state, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            os.unlink(temporary)


def pull_ledger(client, args, root):
    schedule_ids = list(dict.fromkeys(args.schedule))
    logs = Path(args.logs_dir) if args.logs_dir else Path(root) / "logs"
    if client.dry_run:
        for schedule_id in schedule_ids:
            client.preview("GET", f"/schedules/{schedule_id}",
                           deferred="Verify supplied identity_id and exact Coordinator template before reading runs")
            client.preview("GET", "/schedule_runs", query={"identity_id": args.identity,
                           "schedule_id": schedule_id, "limit": 100, "order": "asc"},
                           deferred="Drain all after_id pages; skip pending/running and imported run IDs")
        client.preview("GET", "/schedule_runs/{returned_run_id}", query={"identity_id": args.identity},
                       deferred="Refresh each terminal run; use execution session_id, never source_session_id")
        client.preview("GET", "/sessions/{execution_session_id}/events", query={"order": "asc", "limit": 100},
                       deferred="Drain all pages; validate the whole block in the last coordinator message")
        client.emit({"local_write_plan": {"logs_dir": str(logs), "deferred":
                     "Lock ledger; preserve legacy data; dedupe, append/fsync, atomically checkpoint run IDs and latest equity"}})
        return 0
    runs_by_schedule = []
    for schedule_id in schedule_ids:
        schedule = checked_resource(client.request("GET", f"/schedules/{schedule_id}"), schedule_id)
        if schedule.get("identity_id") != args.identity or schedule.get("template_id") != COORDINATOR:
            raise ClientError("Schedule identity or Coordinator template verification failed")
        execution = schedule.get("execution")
        if not isinstance(execution, dict) or execution.get("session_mode") != "new_session":
            raise ClientError("UNIMPLEMENTED: ledger requires verified new_session execution, not a reused or unknown mode")
        query = {"identity_id": args.identity, "schedule_id": schedule_id, "limit": 100, "order": "asc"}
        runs_by_schedule.append((schedule_id, list(client.pages("/schedule_runs", query))))
    logs.mkdir(parents=True, exist_ok=True)
    state_path = logs / "state.json"
    ledger_path = logs / "decision_log.jsonl"
    failures = 0
    with ledger_path.open("a+", encoding="utf-8") as ledger:
        # Keep the inode stable: all clients lock the ledger, never an atomically replaced state file.
        fcntl.flock(ledger.fileno(), fcntl.LOCK_EX)
        try:
            ledger.seek(0)
            previous = ledger.read()
            existing = [decode_json(line) for line in previous.splitlines() if line.strip()]
            if any(not isinstance(record, dict) for record in existing):
                raise ClientError("Existing ledger contains a non-object record")
            keys = {decision_key(record) for record in existing if "cycle_id" in record}
            state = decode_json(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
            if not isinstance(state, dict):
                raise ClientError("Existing state is not an object")
            imported = state.get("qca_imported_run_ids", [])
            if not isinstance(imported, list) or any(not isinstance(value, str) for value in imported):
                raise ClientError("Existing imported-run checkpoint is malformed")
            imported = list(dict.fromkeys(imported))
            imported_set = set(imported)
            processed = set()
            pending_imports = []
            new_records = []
            observations = []
            for schedule_id, summaries in runs_by_schedule:
                for summary in summaries:
                    run_id = resource_id(summary.get("id"))
                    if run_id in imported_set or run_id in processed:
                        continue
                    processed.add(run_id)
                    if summary.get("status") in ("pending", "running"):
                        client.emit({"run_id": run_id, "skipped": summary["status"]})
                        continue
                    try:
                        if summary.get("status") not in ("completed", "failed", "skipped"):
                            raise ClientError("Unknown schedule-run status")
                        full = checked_resource(client.request("GET", f"/schedule_runs/{run_id}",
                                                               query={"identity_id": args.identity}), run_id)
                        for source in (summary, full):
                            if (source.get("schedule_id") != schedule_id
                                    or source.get("identity_id") != args.identity):
                                raise ClientError("Schedule-run scope mismatch")
                        if full.get("status") in ("pending", "running"):
                            client.emit({"run_id": run_id, "skipped": full["status"]})
                            continue
                        if full.get("status") not in ("completed", "failed", "skipped"):
                            raise ClientError("Unknown schedule-run status")
                        records = run_decisions(client, full.get("session_id"))
                    except ClientError as exc:
                        failures += 1
                        client.emit({"run_id": run_id, "error": str(exc)})
                        continue
                    appended = 0
                    for record in records:
                        key = decision_key(record)
                        if key not in keys:
                            keys.add(key)
                            new_records.append(record)
                            observation = equity_observation(record)
                            if observation is not None:
                                observations.append(observation)
                            appended += 1
                    pending_imports.append({"run_id": run_id, "appended": appended})
            if pending_imports:
                # Include already appended observations so a crash before checkpointing is repairable.
                for record in existing:
                    try:
                        observation = equity_observation(record)
                    except ClientError:
                        continue
                    if observation is not None:
                        observations.append(observation)
                old_time = state.get("equity_as_of_et")
                old_time = aware_time(old_time) if old_time is not None else None
                if observations:
                    latest = max(observations, key=lambda observation: observation[0])
                    if old_time is None or latest[0] > old_time:
                        state["equity"], state["equity_as_of_et"] = latest[1:]
                state["qca_imported_run_ids"] = imported + [item["run_id"] for item in pending_imports]
                if new_records:
                    ledger.seek(0, os.SEEK_END)
                    if previous and not previous.endswith("\n"):
                        ledger.write("\n")
                    for record in new_records:
                        ledger.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
                ledger.flush()
                os.fsync(ledger.fileno())
                atomic_state(state_path, state)
                for item in pending_imports:
                    client.emit({**item, "imported": True})
            client.emit({"imported_runs": len(pending_imports), "appended": len(new_records), "failed_runs": failures})
        finally:
            fcntl.flock(ledger.fileno(), fcntl.LOCK_UN)
    return 1 if failures else 0


def import_session_ledger(client, session_id, owner, root=ROOT):
    session_id = resource_id(session_id)
    owner = identity_id(owner)
    if client.dry_run:
        client.preview("GET", f"/sessions/{session_id}",
                       deferred="Verify idle API Session, owning Identity and Coordinator template")
        client.preview("GET", f"/sessions/{session_id}/events", query={"order": "asc", "limit": 100},
                       deferred="Validate the complete final decision block before any local write")
        return 0
    session = checked_resource(client.request("GET", f"/sessions/{session_id}"), session_id)
    if (session.get("identity_id") != owner or session.get("template", {}).get("id") != COORDINATOR
            or session.get("source_type") != "api" or session.get("status") != "idle"):
        raise ClientError("Standalone Session identity, template, source or idle verification failed")
    records = run_decisions(client, session_id)
    logs = Path(root) / "logs"
    state_path = logs / "state.json"
    with (logs / "decision_log.jsonl").open("r+", encoding="utf-8") as ledger:
        fcntl.flock(ledger.fileno(), fcntl.LOCK_EX)
        try:
            previous = ledger.read()
            existing = [decode_json(line) for line in previous.splitlines() if line.strip()]
            if any(not isinstance(record, dict) for record in existing):
                raise ClientError("Existing ledger contains a non-object record")
            keys = {decision_key(record) for record in existing if "cycle_id" in record}
            state = decode_json(state_path.read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                raise ClientError("Existing state is not an object")
            imported = state.get("qca_imported_session_ids", [])
            if not isinstance(imported, list) or any(not isinstance(value, str) for value in imported):
                raise ClientError("Existing imported-session checkpoint is malformed")
            if session_id in imported:
                client.emit({"session_id": session_id, "already_imported": True, "appended": 0})
                return 0
            new_records = []
            for record in records:
                key = decision_key(record)
                if key not in keys:
                    keys.add(key)
                    new_records.append(record)
            observations = []
            for record in existing + new_records:
                try:
                    observation = equity_observation(record)
                except ClientError:
                    continue
                if observation is not None:
                    observations.append(observation)
            old_time = state.get("equity_as_of_et")
            old_time = aware_time(old_time) if old_time is not None else None
            if observations:
                latest = max(observations, key=lambda observation: observation[0])
                if old_time is None or latest[0] > old_time:
                    state["equity"], state["equity_as_of_et"] = latest[1:]
            state["qca_imported_session_ids"] = list(dict.fromkeys(imported + [session_id]))
            if new_records:
                ledger.seek(0, os.SEEK_END)
                if previous and not previous.endswith("\n"):
                    ledger.write("\n")
                for record in new_records:
                    ledger.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            ledger.flush()
            os.fsync(ledger.fileno())
            atomic_state(state_path, state)
            client.emit({"session_id": session_id, "imported": True, "appended": len(new_records)})
        finally:
            fcntl.flock(ledger.fileno(), fcntl.LOCK_UN)
    return 0


class HelpRequested(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes the offending argument, which might contain a secret.
        raise ClientError("Invalid command-line arguments; use --help")

    def print_help(self, file=None):
        raise HelpRequested(self.format_help())


def make_parser():
    parser = Parser(prog="qca", description="Small Forward client; dry-run performs no HTTP or file writes")
    parser.add_argument("--dry-run", action="store_true", default=False)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(parent, name):
        leaf = parent.add_parser(name)
        leaf.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
        return leaf

    command(commands, "whoami")
    group = command(commands, "identity").add_subparsers(dest="operation", required=True)
    leaf = command(group, "ensure")
    leaf.add_argument("--external-id", required=True)
    leaf.add_argument("--name")
    group = command(commands, "vault").add_subparsers(dest="operation", required=True)
    command(group, "list").add_argument("--identity")
    group = command(commands, "template").add_subparsers(dest="operation", required=True)
    leaf = command(group, "attach-vault")
    leaf.add_argument("--vault", required=True)
    leaf.add_argument("--template", action="append")
    group = command(commands, "session").add_subparsers(dest="operation", required=True)
    leaf = command(group, "run")
    leaf.add_argument("--template", required=True)
    leaf.add_argument("--identity", required=True)
    leaf.add_argument("--message", required=True)
    leaf.add_argument("--timeout", type=float, default=120)
    leaf.add_argument("--poll-interval", type=float, default=2)
    group = command(commands, "schedule").add_subparsers(dest="operation", required=True)
    leaf = command(group, "create")
    for name in ("identity", "template", "environment", "name", "message", "trigger-policy"):
        leaf.add_argument("--" + name, required=True)
    command(group, "list").add_argument("--identity")
    for name in ("pause", "unpause", "run-now"):
        command(group, name).add_argument("schedule_id")
    group = command(commands, "runs").add_subparsers(dest="operation", required=True)
    leaf = command(group, "get")
    leaf.add_argument("run_id")
    leaf.add_argument("--identity")
    group = command(commands, "ledger").add_subparsers(dest="operation", required=True)
    leaf = command(group, "pull")
    leaf.add_argument("--identity", required=True)
    leaf.add_argument("--schedule", action="append", required=True)
    leaf.add_argument("--logs-dir")
    return parser


def validate_arguments(args):
    if getattr(args, "identity", None) is not None:
        identity_id(args.identity)
    for field in ("vault", "environment", "run_id", "schedule_id"):
        if getattr(args, field, None) is not None:
            resource_id(getattr(args, field))
    if getattr(args, "template", None) is not None:
        templates = args.template if isinstance(args.template, list) else [args.template]
        for value in templates:
            resource_id(value)
        if args.command == "template" and any(value not in (COORDINATOR, *CHILDREN) for value in templates):
            raise ClientError("Vault attachment permits only the four known templates")
    for value in getattr(args, "schedule", []) or []:
        resource_id(value)
    for name in ("external_id", "name", "message"):
        value = getattr(args, name, None)
        if value is not None and not value.strip():
            raise ClientError("Names, external IDs and messages must not be empty")
    if args.command == "schedule" and args.operation == "create":
        args.policy = trigger_policy(args.trigger_policy)
    if args.command == "session":
        if any(not math.isfinite(value) or value <= 0 for value in (args.timeout, args.poll_interval)):
            raise ClientError("Timeout and poll interval must be finite positive seconds")


def main(argv=None, *, transport=None, root=ROOT, output=None, sleep=time.sleep, clock=time.monotonic):
    client = Client(token=os.environ.get("QODER_PAT"), transport=transport, output=output)
    try:
        args = make_parser().parse_args(argv)
        validate_arguments(args)
        client.dry_run = args.dry_run
        if not args.dry_run:
            client.token = load_token(root)
        if args.command == "whoami":
            probe = client.request("GET", "/templates", query={"limit": 1})
            if not client.dry_run:
                if not isinstance(probe.get("data"), list) or not isinstance(probe.get("has_more"), bool):
                    raise ClientError("Authentication probe returned an invalid list envelope")
                client.emit({"authenticated": True, "probe": "GET /templates?limit=1",
                             "note": "Authentication probe only; caller identity is not established"})
            return 0
        if args.command == "identity":
            return ensure_identity(client, args)
        if args.command == "vault":
            return list_vaults(client, args)
        if args.command == "template":
            return attach_vault(client, args)
        if args.command == "session":
            return run_session(client, args, sleep, clock)
        if args.command == "schedule":
            return schedules(client, args)
        if args.command == "runs":
            result = client.request("GET", f"/schedule_runs/{args.run_id}", query={"identity_id": args.identity})
            if not client.dry_run:
                checked_resource(result, args.run_id)
                client.emit(safe_summary(result, RUN_FIELDS))
            return 0
        if args.command == "ledger":
            return pull_ledger(client, args, root)
        raise ClientError("Unsupported command")
    except HelpRequested as exc:
        client.emit({"help": str(exc)})
        return 0
    except ClientError as exc:
        error = {"error": str(exc)}
        if exc.status is not None:
            error["status"] = exc.status
        client.emit(error)
        return 1
    except KeyboardInterrupt:
        client.emit({"error": "Interrupted; no automatic retry"})
        return 130
    except Exception:
        client.emit({"error": "Local operation failed; no automatic retry"})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
