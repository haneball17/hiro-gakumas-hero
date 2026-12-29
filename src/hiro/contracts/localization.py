"""只读本地化语义契约（H2）：保留 OCR 原文、规整文本、候选语义与资源纪元指纹。

不改动现有 ``Text(text, rect, conf)`` 和日文契约；只有唯一命中（``MatchStatus.UNIQUE``）
才允许携带标准语义 ID / 日文标签 / 主数据 ID。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum


class MatchStatus(str, Enum):
    UNIQUE = "unique"
    AMBIGUOUS = "ambiguous"
    UNKNOWN = "unknown"


class LocalizationSourceKind(str, Enum):
    KEYED = "keyed"
    RAW_JP = "raw_jp"
    FORMAT = "format"
    CARD_MULTI_KEY = "card_multi_key"


class DictionaryState(str, Enum):
    READY = "ready"
    UNAVAILABLE = "unavailable"
    UPDATING = "updating"
    CORRUPT = "corrupt"
    UNKNOWN_VERSION = "unknown_version"


@dataclass(frozen=True)
class SemanticContext:
    """消歧上下文：资源键或原文之外的页、弹窗、控件路径、区域与用途。"""

    page: str | None = None
    modal: str | None = None
    control_path: str | None = None
    region: str | None = None
    purpose: str | None = None


@dataclass(frozen=True)
class SemanticCandidate:
    """一条本地词表候选语义。"""

    key: str
    jp_text: str | None
    semantic_id: str | None
    source_kind: LocalizationSourceKind
    origin: str  # "pack" | "override" | "master_table"
    display_text: str = ""
    master_id: str | None = None
    table: str | None = None
    upgrade_count: int | None = None


@dataclass(frozen=True)
class LocalizedTextHit:
    """单条文字的本地化匹配结果（只读）。"""

    raw_text: str
    normalized_text: str
    source: str  # "ocr" | "snapshot"
    rect: tuple[int, int, int, int]
    conf: float
    frame_seq: int | None
    status: MatchStatus
    matched: SemanticCandidate | None
    candidates: tuple[SemanticCandidate, ...]
    jp_label: str | None
    master_id: str | None
    variants_used: tuple[str, ...] = ()

    @property
    def is_unique(self) -> bool:
        return self.status is MatchStatus.UNIQUE and self.matched is not None


@dataclass(frozen=True)
class ResourceEpoch:
    """本地化资源纪元指纹：任一项变化都应作废识别缓存和未执行动作。"""

    session_id: str
    index_digest: str
    text_pack_versions: tuple[tuple[str, str], ...]
    texture_pack_versions: tuple[tuple[str, str], ...]
    texture_enabled: bool
    font_digest: str | None
    overrides_digest: str
    locale: str = "zh-CN"
    font_path: str | None = None

    def fingerprint(self) -> str:
        """规范化 JSON 的 SHA-256 指纹，用于缓存键与会话校验。"""
        payload = {
            "session_id": self.session_id,
            "locale": self.locale,
            "index_digest": self.index_digest,
            "text_pack_versions": list(self.text_pack_versions),
            "texture_pack_versions": list(self.texture_pack_versions),
            "texture_enabled": self.texture_enabled,
            "font_path": self.font_path,
            "font_digest": self.font_digest,
            "overrides_digest": self.overrides_digest,
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()
