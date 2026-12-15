"""Loopback GakuAutoTools protocol clients (zero hiro imports)."""

from .r2 import decode_r2_ui_snapshot, parse_status_v1
from .transport import (
    ALLOWED_HOSTS,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_READ_TIMEOUT_S,
    DEFAULT_WRITE_TIMEOUT_S,
    InvalidHostError,
    LocalHttpTransport,
    PostSendTransportError,
    PreSendTransportError,
    classify_write_http_response,
    parse_identity_from_status,
    parse_optional_int,
    redact_token,
)

__all__ = [
    "ALLOWED_HOSTS",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEFAULT_READ_TIMEOUT_S",
    "DEFAULT_WRITE_TIMEOUT_S",
    "InvalidHostError",
    "LocalHttpTransport",
    "PostSendTransportError",
    "PreSendTransportError",
    "classify_write_http_response",
    "decode_r2_ui_snapshot",
    "parse_identity_from_status",
    "parse_optional_int",
    "parse_status_v1",
    "redact_token",
]
