"""Loopback protocol decoders for GakuAutoTools (must not import hiro)."""

from .r2 import decode_r2_ui_snapshot, parse_status_v1

__all__ = ["decode_r2_ui_snapshot", "parse_status_v1"]
