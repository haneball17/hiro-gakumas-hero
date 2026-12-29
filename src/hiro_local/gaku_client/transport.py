"""Pure-stdlib loopback HTTP transport and wire classification for GakuAutoTools (zero hiro imports)."""

from __future__ import annotations

import http.client
import json
from typing import Any

from hiro_local_core import InputDispatchOutcome, SessionIdentity, normalize_scope_key

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17170
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

DEFAULT_READ_TIMEOUT_S = 3.0
DEFAULT_WRITE_TIMEOUT_S = 4.0


def redact_token(text: str, token: str | None) -> str:
    """Remove plaintext token occurrences from logs and error messages."""
    if not token:
        return text
    return text.replace(token, "<redacted>")


def parse_optional_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def parse_identity_from_status(payload: dict[str, Any], fallback_dir: str = "") -> SessionIdentity:
    """Decode SessionIdentity from GakuAutoTools /status payload."""
    pid = parse_optional_int(payload.get("pid") or payload.get("processId") or payload.get("gamePid"))
    start_time = payload.get("processStartTime") or payload.get("startTime") or payload.get("sessionStartTime")
    start_str = str(start_time) if start_time is not None and str(start_time) != "" else None
    paths = payload.get("paths")
    native_root = paths.get("gameRoot") if isinstance(paths, dict) else None
    install_dir = str(
        payload.get("gameRoot")
        or payload.get("installDir")
        or payload.get("gameDir")
        or native_root
        or fallback_dir
        or ""
    )
    return SessionIdentity(pid=pid, start_time=start_str, install_dir=normalize_scope_key(install_dir))


class InvalidHostError(ValueError):
    """Raised when a non-loopback host is configured for GakuAutoTools."""


class PreSendTransportError(OSError):
    """Connection or request failed before any bytes were transmitted."""


class PostSendTransportError(OSError):
    """Request was transmitted but response was lost, timed out, or disconnected."""


class LocalHttpTransport:
    """Pure-stdlib loopback HTTP client that separates pre-send and post-send failures."""

    def __init__(self, host: str, port: int, token: str | None = None) -> None:
        host_clean = (host or "").strip().lower()
        if host_clean not in ALLOWED_HOSTS:
            raise InvalidHostError(f"GakuAutoTools 仅允许连接本机地址，拒绝 {host!r}")
        self.host = host_clean
        self.port = int(port)
        self.token = token or ""

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float = DEFAULT_READ_TIMEOUT_S,
    ) -> tuple[int, dict[str, str], bytes]:
        """Send one HTTP request and return (status, lowercased_headers, body_bytes)."""
        headers: dict[str, str] = {"Accept": "*/*"}
        if self.token:
            headers["X-Gaku-Token"] = self.token
        payload: bytes | None = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))

        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        sent = False
        try:
            try:
                conn.connect()
            except (ConnectionRefusedError, TimeoutError, OSError) as exc:
                raise PreSendTransportError(redact_token(str(exc), self.token)) from exc
            sent = True
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        except PreSendTransportError:
            raise
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            msg = redact_token(str(exc), self.token)
            if sent:
                raise PostSendTransportError(msg) from exc
            raise PreSendTransportError(msg) from exc
        finally:
            conn.close()


def classify_write_http_response(
    status: int,
    raw: bytes,
    *,
    action_id: str,
    action_kind: str,
) -> InputDispatchOutcome:
    """Classify an HTTP write response into Accepted, Rejected/NotSent, or Unknown."""
    if status in (401, 403):
        return InputDispatchOutcome(
            kind="rejected",
            reason=f"token_rejected:{status}",
            action_id=action_id,
            http_status=status,
        )
    if status == 404:
        return InputDispatchOutcome(
            kind="rejected",
            reason=f"capability_missing:{action_kind}",
            action_id=action_id,
            http_status=status,
        )
    if status in (400, 422):
        return InputDispatchOutcome(
            kind="rejected",
            reason=f"bad_request:{status}",
            action_id=action_id,
            http_status=status,
        )
    if status >= 500:
        return InputDispatchOutcome(
            kind="unknown",
            reason=f"服务端返回非确定状态 HTTP {status}",
            action_id=action_id,
            http_status=status,
        )

    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return InputDispatchOutcome(
            kind="unknown",
            reason=f"响应体截断或非合法 JSON：{exc}",
            action_id=action_id,
            http_status=status,
        )

    if isinstance(parsed, dict) and parsed.get("ok") is False and parsed.get("executed") is False:
        return InputDispatchOutcome(
            kind="rejected",
            reason=f"pre_exec_rejected:{parsed.get('error') or parsed}",
            action_id=action_id,
            http_status=status,
            payload=parsed,
        )

    return InputDispatchOutcome(
        kind="accepted",
        reason="submitted",
        action_id=action_id,
        http_status=status,
        payload=parsed if isinstance(parsed, dict) else {},
    )
