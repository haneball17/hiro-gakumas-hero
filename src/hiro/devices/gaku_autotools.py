"""Windows DMM GakuAutoTools 设备实现与输入安全控制。

实现设计文档《Windows DMM 接入 GakuAutoTools》的设备与坐标层：
- 仅连接本机 HTTP 服务（127.0.0.1 / localhost），使用安装期生成的 X-Gaku-Token 认证，日志与报错严格脱敏；
- 校验 /frame.raw 的 BGR24 格式、尺寸与字节长度，经 LogicalScreen 映射为 720x1280 / 1280x720；
- 点击与滑动反算时核对实际客户区与抓帧尺寸，尺寸/DPI/裁切变化或进程切换时废弃旧截图与坐标；
- 严格区分输入发送前被拒绝（PRE_SEND_REJECTED）、已提交（SUBMITTED）与结果不明（OUTCOME_UNKNOWN）；
- 当输入可能已发出但结果不明时，冻结该会话全部自动输入（跨重试/补点/改名取消/救援/日常/重连均生效），
  当前协议无法证明输入执行结果，保持冻结，直到玩家确认恢复；
- 只读预览（preview_screenshot）只查询现有会话，不激活窗口、不抢占输入、不解除冻结。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlencode

from hiro_local.gaku_client.transport import (
    ALLOWED_HOSTS,  # noqa: F401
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
    redact_token,  # noqa: F401
)
from hiro_local.store.pending_store import FilePendingRecordStore, default_pending_dir
from hiro_local_core import (
    Binding,
    InputDispatchOutcome,
    InputIntent,
    InputPermit,
    InputSafetyController,
    ManualRecoveryConfirmation,
    PendingActionRecord,
    PendingLoadResult,
    PendingStorePort,
    RecoveryOutcome,
    SafetyState,
    SessionBinder,
    SessionBindingError,
    SessionIdentity,
    compute_instance_ref,
    normalize_scope_key,
    parse_session_key_identity,
)

import numpy as np

from .base import DeviceGone, DeviceUnavailable, LogicalScreen, settled_frame

logger = logging.getLogger(__name__)

DEFAULT_READ_RETRIES = 2
DEFAULT_READ_RETRY_DELAY_S = 0.15
DEFAULT_VERIFY_TIMEOUT_S = 5.0
DEFAULT_VERIFY_POLL_S = 0.25
DEFAULT_TAP_HOLD_MS = 60
DEFAULT_SWIPE_FPS = 60
DEFAULT_LIVE_BLACK_WAIT_S = 8.0
DEFAULT_LIVE_BLACK_POLL_S = 0.25
DEFAULT_NON_LIVE_BLACK_WAIT_S = 1.5
DEFAULT_LIVE_CONTEXT_TTL_S = 30.0
DEFAULT_CAPTURE_503_RETRIES = 3
DEFAULT_CAPTURE_503_POLL_S = 0.15


class ErrorCode(str, Enum):
    """桌面与 CLI 共用的结构化故障分类码。"""

    INVALID_HOST = "invalid_host"
    GAME_NOT_RUNNING = "game_not_running"
    PLUGIN_NOT_READY = "plugin_not_ready"
    TOKEN_REJECTED = "token_rejected"
    FRAME_ERROR = "frame_error"
    CONNECTION_LOST = "connection_lost"
    SESSION_MISMATCH = "session_mismatch"
    GEOMETRY_CHANGED = "geometry_changed"
    INPUT_FROZEN = "input_frozen"
    CAPABILITY_MISSING = "capability_missing"


class InputOutcome(str, Enum):
    """输入请求的确定性三态分类。"""

    PRE_SEND_REJECTED = "pre_send_rejected"
    SUBMITTED = "submitted"
    OUTCOME_UNKNOWN = "outcome_unknown"


def normalize_install_dir(path: str | Path | None) -> str:
    """规范化游戏安装目录路径，用于跨进程与会话归属比对。"""
    if not path:
        return ""
    raw = str(path).strip().strip('"').strip("'")
    if not raw:
        return ""
    if os.name != "nt" and (
        (len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in "\\/") or raw.startswith("\\\\")
    ):
        return normalize_scope_key(raw)
    norm = os.path.normpath(os.path.realpath(raw))
    return normalize_scope_key(norm)


class GakuDeviceError(DeviceUnavailable):
    """GakuAutoTools 设备不可用/状态错误，携带结构化错误码。"""

    def __init__(self, code: ErrorCode, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


class GakuConnectionLost(DeviceGone):
    """已建立的 GakuAutoTools 会话中途连接丢失或进程退出。"""

    def __init__(self, code: ErrorCode, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


class TokenRejectedError(GakuDeviceError):
    def __init__(self, message: str = "GakuAutoTools 令牌被拒绝"):
        super().__init__(ErrorCode.TOKEN_REJECTED, message)


class PluginNotReadyError(GakuDeviceError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(ErrorCode.PLUGIN_NOT_READY, message, details=details)


class GameNotRunningError(GakuDeviceError):
    def __init__(self, message: str = "DMM 游戏未启动或 GakuAutoTools 端口未监听"):
        super().__init__(ErrorCode.GAME_NOT_RUNNING, message)


class FrameValidationError(GakuDeviceError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(ErrorCode.FRAME_ERROR, message, details=details)


class SessionMismatchError(GakuConnectionLost):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(ErrorCode.SESSION_MISMATCH, message, details=details)


class GeometryChangedError(GakuDeviceError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(ErrorCode.GEOMETRY_CHANGED, message, details=details)


class CapabilityMissingError(GakuDeviceError):
    def __init__(self, capability: str, message: str):
        super().__init__(ErrorCode.CAPABILITY_MISSING, message, details={"capability": capability})
        self.capability = capability


class InputFrozenError(GakuDeviceError):
    """当前会话存在结果不明的输入，全部自动输入已冻结。"""

    def __init__(
        self,
        message: str,
        *,
        outcome: InputOutcome = InputOutcome.PRE_SEND_REJECTED,
        frozen_action: FrozenAction | None = None,
    ):
        super().__init__(
            ErrorCode.INPUT_FROZEN,
            message,
            details={"outcome": outcome.value, "action": frozen_action.kind if frozen_action else None},
        )
        self.outcome = outcome
        self.frozen_action = frozen_action


@dataclass(frozen=True)
class FrameMeta:
    """一次 BGR24 抓帧的元数据与归属信息。"""

    native_size: tuple[int, int]
    logical_size: tuple[int, int]
    client_size: tuple[int, int] | None
    orientation: str
    frame_source: str
    unity_frame: int | None
    session_key: str
    captured_at: float
    frame_hash: str
    is_duplicate: bool


@dataclass(frozen=True)
class FrozenAction:
    """导致会话输入冻结的未决动作快照。"""

    kind: str
    params: dict[str, Any]
    session_key: str
    sent_at: float
    pre_unity_frame: int | None
    pre_frame_hash: str | None
    reason: str


@dataclass
class ReadinessReport:
    """分开报告插件健康、UI 树、首帧与虚拟输入就绪状态。"""

    plugin_healthy: bool = False
    window_found: bool = False
    ui_readable: bool = False
    first_frame_valid: bool = False
    virtual_input_ready: bool = False
    session_bound: bool = False
    text_input_ready: bool = False
    version: str = ""
    frame_source: str = ""
    client_size: tuple[int, int] | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return (
            self.plugin_healthy
            and self.window_found
            and self.ui_readable
            and self.first_frame_valid
            and self.virtual_input_ready
            and self.session_bound
        )


def _frame_digest(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=16).hexdigest()


_parse_optional_int = parse_optional_int


def _identity_from_status(payload: dict[str, Any], fallback_dir: str = "") -> SessionIdentity:
    return parse_identity_from_status(payload, fallback_dir=normalize_install_dir(fallback_dir))


def _parse_session_key_identity(key: str) -> SessionIdentity | None:
    return parse_session_key_identity(key)


def session_ref(identity: SessionIdentity) -> str:
    return hashlib.sha256(identity.session_key.encode()).hexdigest()


def resolve_local_port_identity(port: int) -> SessionIdentity | None:
    """在 Windows 上按本机监听端口解析进程 PID、启动时间与安装目录（补齐上游 /status 缺少 pid 的情况）。"""
    if os.name != "nt":
        return None
    import ctypes
    import socket
    from ctypes import wintypes

    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    try:
        iphlpapi = ctypes.windll.iphlpapi
        size = wintypes.DWORD(0)
        iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if size.value <= 0:
            return None
        buf = (ctypes.c_ubyte * size.value)()
        ret = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if ret != 0:
            return None
        count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD)).contents.value
        row_offset = ctypes.sizeof(wintypes.DWORD)
        row_size = ctypes.sizeof(MIB_TCPROW_OWNER_PID)
        pid: int | None = None
        for i in range(count):
            row = MIB_TCPROW_OWNER_PID.from_buffer(buf, row_offset + i * row_size)
            local_port = socket.ntohs(row.dwLocalPort & 0xFFFF)
            if local_port == int(port) and row.dwOwningPid > 0:
                pid = int(row.dwOwningPid)
                break
        if pid is None:
            return None
    except Exception:  # noqa: BLE001
        return None

    start_str: str | None = None
    install_dir = ""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            try:
                ct, et, kt, ut = (wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME())
                if kernel32.GetProcessTimes(
                    handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)
                ):
                    ft = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
                    if ft > 0:
                        start_str = str(ft)
                buf_len = wintypes.DWORD(32768)
                path_buf = ctypes.create_unicode_buffer(buf_len.value)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(buf_len)):
                    exe_path = Path(path_buf.value)
                    install_dir = normalize_install_dir(exe_path.parent)
            finally:
                kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        pass

    return SessionIdentity(pid=pid, start_time=start_str, install_dir=install_dir)


_PreSendTransportError = PreSendTransportError
_PostSendTransportError = PostSendTransportError


class _LocalHttpTransport(LocalHttpTransport):
    """兼容包装：将 InvalidHostError 转为 GakuDeviceError(ErrorCode.INVALID_HOST)。"""

    def __init__(self, host: str, port: int, token: str | None = None):
        try:
            super().__init__(host, port, token=token)
        except InvalidHostError as exc:
            raise GakuDeviceError(ErrorCode.INVALID_HOST, str(exc)) from exc


class _InMemoryFreezePendingStore:
    """将 GakuAutoToolsDevice._SESSION_FREEZES 与 InputSafetyController 双向同步的内存存储适配器。"""

    def __init__(self, device: GakuAutoToolsDevice) -> None:
        self._dev = device

    def load(self) -> PendingLoadResult:
        frozen = self._dev.frozen_action
        if frozen is None:
            return PendingLoadResult(status="empty")
        ident = self._dev._binder.bound
        action_id = self._dev._FREEZE_ACTION_IDS.get(frozen.session_key) or f"frozen-{frozen.session_key}"
        rec = PendingActionRecord(
            schema_version=1,
            action_id=action_id,
            kind=frozen.kind,
            state="frozen",
            instance_ref=compute_instance_ref(self._dev._scope_key()),
            pid=ident.pid if ident else None,
            process_start=ident.start_time if ident else None,
            task_epoch=self._dev._binder.task_epoch,
            geometry_epoch=self._dev._safety.geometry_epoch,
            input_digest="",
            pre_frame_seq=frozen.pre_unity_frame,
            pre_frame_hash=frozen.pre_frame_hash,
            reason=frozen.reason,
            sent_at=frozen.sent_at,
        )
        return PendingLoadResult(status="record", record=rec)

    def save_atomic(self, record: PendingActionRecord) -> None:
        self._dev._FREEZE_ACTION_IDS[self._dev.session_key] = record.action_id
        if record.state == "frozen":
            self._dev._SESSION_FREEZES[self._dev.session_key] = FrozenAction(
                kind=record.kind,
                params={},
                session_key=self._dev.session_key,
                sent_at=record.sent_at,
                pre_unity_frame=record.pre_frame_seq,
                pre_frame_hash=record.pre_frame_hash,
                reason=record.reason,
            )

    def clear_atomic(self, action_id: str) -> None:
        del action_id
        self._dev._clear_matching_freezes()


class GakuAutoToolsDevice:
    """Windows DMM 的 GakuAutoTools 设备实现。

    遵守 hiro.devices.base.Device 契约：connect / close / screenshot / tap / swipe / alive / orientation。
    """

    # 按 session_key 持久化冻结状态，确保同一会话即使重连也受同一冻结约束
    _SESSION_FREEZES: ClassVar[dict[str, FrozenAction]] = {}
    _FREEZE_ACTION_IDS: ClassVar[dict[str, str]] = {}

    def __init__(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        token: str | None = None,
        install_dir: str | Path | None = None,
        expected_identity: SessionIdentity | None = None,
        read_timeout: float = DEFAULT_READ_TIMEOUT_S,
        write_timeout: float = DEFAULT_WRITE_TIMEOUT_S,
        read_retries: int = DEFAULT_READ_RETRIES,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        require_identity: bool = False,
        identity_resolver: Callable[[int], SessionIdentity | None] | None = None,
        activate: bool | None = None,
        keep_bottom: bool | None = None,
        live_black_wait_s: float | None = None,
        non_live_black_wait_s: float | None = None,
        capture_503_retries: int = DEFAULT_CAPTURE_503_RETRIES,
        pending_dir: str | Path | None = None,
        pending_store: PendingStorePort | None = None,
        lease_check: Callable[[], bool] | None = None,
        require_lease: bool = True,
        require_guard_approval: bool = True,
    ) -> None:
        self.name = "dmm-gakuautotools"
        self.host = host or os.environ.get("HIRO_GAKU_HOST") or DEFAULT_HOST
        self.port = int(port or os.environ.get("HIRO_GAKU_PORT") or DEFAULT_PORT)
        self._token = token if token is not None else (os.environ.get("HIRO_GAKU_TOKEN") or "")
        self.install_dir = normalize_install_dir(install_dir or os.environ.get("HIRO_DMM_GAME_DIR"))
        self._expected_identity = expected_identity
        self._require_identity = require_identity
        self._identity_resolver = identity_resolver
        self._activate = (
            bool(activate)
            if activate is not None
            else os.environ.get("HIRO_GAKU_ACTIVATE", "").strip().lower() in ("1", "true", "yes")
        )
        self.read_timeout = float(read_timeout)
        self.write_timeout = float(write_timeout)
        self.read_retries = max(0, int(read_retries))
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep

        self._http = _LocalHttpTransport(self.host, self.port, self._token)
        self._screen = LogicalScreen()
        self._connected = False
        self._binder = SessionBinder(expected_identity=expected_identity, require_identity=require_identity)
        self._guard_active = False
        self._guard_allowed_kind: str | None = None
        self._guard_consumed = False
        self._guard_policy_revision = "v1"
        self._frame_seq = 0
        self._uses_external_store = False
        self._require_lease = bool(require_lease)
        self._attached_lease: Any = None

        if pending_store is not None:
            self._pending_store: PendingStorePort = pending_store
            self._uses_external_store = True
        else:
            resolved_pending_dir = default_pending_dir(pending_dir)
            self._pending_store = FilePendingRecordStore(
                resolved_pending_dir,
                compute_instance_ref(self._scope_key()),
            )
            self._uses_external_store = True

        effective_lease_check = (
            lease_check if lease_check is not None else (self._default_lease_check if self._require_lease else None)
        )
        self._lease_check = effective_lease_check
        self._safety = InputSafetyController(
            self._pending_store,
            require_guard_approval=require_guard_approval,
            lease_check=effective_lease_check,
            clock=self._clock,
        )
        self._safety.bind(self._current_binding())

        self._last_status: dict[str, Any] | None = None
        self._last_frame_meta: FrameMeta | None = None
        self._last_frame_img: np.ndarray | None = None
        self._last_client_size: tuple[int, int] | None = None
        self._last_frame_source: str | None = None
        self._last_outcome: InputOutcome | None = None
        self._capabilities: set[str] = set()
        if keep_bottom is not None:
            self._keep_bottom: bool | None = bool(keep_bottom)
        else:
            raw_kb = os.environ.get("HIRO_GAKU_KEEP_BOTTOM", "").strip().lower()
            self._keep_bottom = (
                True if raw_kb in ("1", "true", "yes") else (False if raw_kb in ("0", "false", "no") else None)
            )
        if live_black_wait_s is not None:
            self._live_black_wait_s = max(0.0, float(live_black_wait_s))
        else:
            try:
                self._live_black_wait_s = max(
                    0.0, float(os.environ.get("HIRO_DMM_LIVE_BLACK_WAIT_S") or DEFAULT_LIVE_BLACK_WAIT_S)
                )
            except ValueError:
                self._live_black_wait_s = DEFAULT_LIVE_BLACK_WAIT_S
        if non_live_black_wait_s is not None:
            self._non_live_black_wait_s = max(0.0, float(non_live_black_wait_s))
        else:
            try:
                self._non_live_black_wait_s = max(
                    0.0, float(os.environ.get("HIRO_DMM_NON_LIVE_BLACK_WAIT_S") or DEFAULT_NON_LIVE_BLACK_WAIT_S)
                )
            except ValueError:
                self._non_live_black_wait_s = DEFAULT_NON_LIVE_BLACK_WAIT_S
        self._capture_503_retries = max(0, int(capture_503_retries))
        self._last_active_scene: str = ""
        self._last_live_seen_at: float | None = None
        self._was_minimized: bool = False
        self.input_send_count: int = 0
        self.input_send_history: list[dict[str, Any]] = []

    @property
    def _bound_identity(self) -> SessionIdentity | None:
        return self._binder.bound

    @_bound_identity.setter
    def _bound_identity(self, value: SessionIdentity | None) -> None:
        self._binder.bound = value

    def _scope_key(self) -> str:
        if self.install_dir:
            return normalize_install_dir(self.install_dir)
        if self._binder.bound is not None and self._binder.bound.install_dir:
            return normalize_install_dir(self._binder.bound.install_dir)
        host_norm = (self.host or "").strip().lower()
        if host_norm in ("localhost", "::1", "[::1]"):
            host_norm = "127.0.0.1"
        return f"host={host_norm}:{self.port}"

    def _current_binding(self) -> Binding:
        return self._binder.to_binding(self._scope_key())

    @property
    def orientation(self) -> str:
        return self._screen.orientation

    @property
    def session_identity(self) -> SessionIdentity | None:
        return self._binder.bound

    @property
    def session_key(self) -> str:
        if self._binder.bound is not None:
            return self._binder.bound.session_key
        return f"host={self.host}:{self.port}|dir={self.install_dir}"

    @property
    def last_frame_meta(self) -> FrameMeta | None:
        return self._last_frame_meta

    @property
    def last_input_outcome(self) -> InputOutcome | None:
        return self._last_outcome

    @property
    def safety_state(self) -> SafetyState:
        self._safety.refresh_pending()
        return self._safety.state

    @property
    def pending_action_record(self) -> PendingActionRecord | None:
        return self._safety.refresh_pending()

    def _matching_freeze_keys(self) -> list[str]:
        keys: list[str] = []
        if self.session_key in self._SESSION_FREEZES:
            keys.append(self.session_key)
        if self._binder.bound is not None:
            for key in self._SESSION_FREEZES:
                if key in keys:
                    continue
                entry_id = _parse_session_key_identity(key)
                if entry_id is not None and self._binder.bound.matches(entry_id):
                    keys.append(key)
        return keys

    def _clear_matching_freezes(self) -> None:
        for key in self._matching_freeze_keys():
            self._SESSION_FREEZES.pop(key, None)
            self._FREEZE_ACTION_IDS.pop(key, None)
        self._SESSION_FREEZES.pop(self.session_key, None)
        self._FREEZE_ACTION_IDS.pop(self.session_key, None)

    @property
    def frozen_action(self) -> FrozenAction | None:
        if self._uses_external_store:
            rec = self._safety.refresh_pending()
            if rec is not None:
                return FrozenAction(
                    kind=rec.kind,
                    params={},
                    session_key=self.session_key,
                    sent_at=rec.sent_at,
                    pre_unity_frame=rec.pre_frame_seq,
                    pre_frame_hash=rec.pre_frame_hash,
                    reason=rec.reason,
                )
        keys = self._matching_freeze_keys()
        return self._SESSION_FREEZES[keys[0]] if keys else None

    @property
    def is_input_frozen(self) -> bool:
        return self.frozen_action is not None

    @property
    def requires_fresh_observation(self) -> bool:
        return bool(self._safety.require_fresh_observation or self._last_frame_meta is None)

    def attach_lease(self, lease: Any) -> None:
        """绑定当前任务的跨进程操作权租约。"""
        self._attached_lease = lease

    @property
    def lease(self) -> Any:
        return self._attached_lease

    def _default_lease_check(self) -> bool:
        lease = self._attached_lease
        if lease is None or not bool(getattr(lease, "is_held", False)):
            return False
        covers = getattr(lease, "covers_dir", None)
        if callable(covers) and self.install_dir:
            return bool(covers(self.install_dir))
        return True

    @contextlib.contextmanager
    def begin_guarded_intent(self, kind: str | None = None, policy_revision: str = "guard-v1") -> Iterator[None]:
        """标记当前调用链已通过 GuardedDevice 危险词/弹窗审核（按动作类型一次性消费）。"""
        prev_active = self._guard_active
        prev_kind = self._guard_allowed_kind
        prev_consumed = self._guard_consumed
        prev_rev = self._guard_policy_revision
        self._guard_active = True
        self._guard_allowed_kind = kind
        self._guard_consumed = False
        self._guard_policy_revision = policy_revision
        try:
            yield
        finally:
            self._guard_active = prev_active
            self._guard_allowed_kind = prev_kind
            self._guard_consumed = prev_consumed
            self._guard_policy_revision = prev_rev

    # ------------------------------------------------------------------ 会话与状态
    def _invalidate_cached_frame(self) -> None:
        """几何、帧来源或会话变化时废弃上次截图、坐标与待执行动作依据。"""
        self._screen.native = None
        self._screen.crop = None
        self._last_frame_meta = None
        self._last_frame_img = None
        self._safety.invalidate_observation()

    def _read_request(self, path: str, *, allow_retry: bool = True) -> tuple[int, dict[str, str], bytes]:
        attempts = 1 + (self.read_retries if allow_retry else 0)
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                status, headers, raw = self._http.request("GET", path, timeout=self.read_timeout)
            except _PreSendTransportError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    self._sleep(DEFAULT_READ_RETRY_DELAY_S * (attempt + 1))
                    continue
                if self._connected:
                    raise GakuConnectionLost(
                        ErrorCode.CONNECTION_LOST,
                        f"GakuAutoTools 连接中途丢失（{path}）：{exc}",
                    ) from exc
                raise GameNotRunningError(f"无法连接 GakuAutoTools（{self.host}:{self.port}）：{exc}") from exc
            except _PostSendTransportError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    self._sleep(DEFAULT_READ_RETRY_DELAY_S * (attempt + 1))
                    continue
                raise GakuConnectionLost(
                    ErrorCode.CONNECTION_LOST,
                    f"GakuAutoTools 读取超时或连接中断（{path}）：{exc}",
                ) from exc

            if status in (401, 403):
                raise TokenRejectedError(f"GakuAutoTools 令牌被拒绝（HTTP {status}）")
            if status >= 500 and attempt + 1 < attempts:
                self._sleep(DEFAULT_READ_RETRY_DELAY_S * (attempt + 1))
                continue
            return status, headers, raw

        raise GakuConnectionLost(ErrorCode.CONNECTION_LOST, f"GakuAutoTools 读取失败：{last_exc}")

    def _get_json(self, path: str, *, allow_retry: bool = True) -> dict[str, Any]:
        status, _headers, raw = self._read_request(path, allow_retry=allow_retry)
        if status == 404:
            raise CapabilityMissingError(path, f"GakuAutoTools 未提供接口 {path}（HTTP 404）")
        if status >= 400:
            raise PluginNotReadyError(
                f"GakuAutoTools {path} 返回 HTTP {status}",
                details={"status": status, "path": path},
            )
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PluginNotReadyError(f"GakuAutoTools {path} 返回无效 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise PluginNotReadyError(f"GakuAutoTools {path} 返回非对象 JSON")
        return data

    def _migrate_session_freeze(self, old_key: str, new_identity: SessionIdentity) -> None:
        """身份单调补齐（如补齐 pid、start_time 或 install_dir）时迁移兼容的会话冻结键。"""
        new_key = new_identity.session_key
        if old_key != new_key:
            frozen = self._SESSION_FREEZES.pop(old_key, None)
            aid = self._FREEZE_ACTION_IDS.pop(old_key, None)
            if frozen is not None and new_key not in self._SESSION_FREEZES:
                self._SESSION_FREEZES[new_key] = replace(frozen, session_key=new_key)
                if aid is not None:
                    self._FREEZE_ACTION_IDS[new_key] = aid
            if self._last_frame_meta is not None and self._last_frame_meta.session_key == old_key:
                self._last_frame_meta = replace(self._last_frame_meta, session_key=new_key)

        for key in list(self._SESSION_FREEZES):
            if key == new_key:
                continue
            entry_id = _parse_session_key_identity(key)
            if entry_id is not None and new_identity.refines(entry_id):
                frozen = self._SESSION_FREEZES.pop(key)
                aid = self._FREEZE_ACTION_IDS.pop(key, None)
                if new_key not in self._SESSION_FREEZES:
                    self._SESSION_FREEZES[new_key] = replace(frozen, session_key=new_key)
                    if aid is not None:
                        self._FREEZE_ACTION_IDS[new_key] = aid

    def _verify_and_bind_identity(self, status_payload: dict[str, Any]) -> SessionIdentity:
        observed = _identity_from_status(
            status_payload, fallback_dir="" if self._require_identity else self.install_dir
        )
        if self._identity_resolver is not None and (
            observed.pid is None or not observed.start_time or not observed.install_dir
        ):
            resolved = self._identity_resolver(self.port)
            if resolved is not None:
                if not observed.matches(resolved):
                    self._invalidate_cached_frame()
                    raise SessionMismatchError(
                        f"/status 与本机端口进程身份冲突：status={observed.session_key}, resolver={resolved.session_key}",
                        details={"expected": observed.session_key, "observed": resolved.session_key},
                    )
                observed = observed.merge(resolved)
        if self._require_identity and (
            not observed.is_bound()
            or not observed.start_time
            or not observed.install_dir
            or (self.install_dir and not SessionIdentity(install_dir=self.install_dir).matches(observed))
        ):
            self._invalidate_cached_frame()
            raise SessionMismatchError("游戏进程身份不完整或安装目录与任务不符")
        try:
            merged, old_key, changed = self._binder.verify_and_bind(observed)
        except SessionBindingError as exc:
            self._invalidate_cached_frame()
            raise SessionMismatchError(
                f"游戏会话已切换或归属不匹配：{exc}",
                details={"expected": exc.expected, "observed": exc.observed},
            ) from exc
        if merged.install_dir and self.install_dir != merged.install_dir:
            self.install_dir = merged.install_dir
        rebind = getattr(self._pending_store, "rebind_scope", None)
        if callable(rebind):
            rebind(compute_instance_ref(self._scope_key()))
        if changed:
            self._migrate_session_freeze(old_key, merged)
        self._safety.bind(self._current_binding())
        self._safety.refresh_pending()
        return merged

    def fetch_health(self) -> dict[str, Any]:
        return self._get_json("/health")

    def fetch_status(self) -> dict[str, Any]:
        data = self._get_json("/status")
        self._verify_and_bind_identity(data)
        self._last_status = data
        return data

    def probe_capabilities(self) -> set[str]:
        """探测当前插件声明的可选能力（例如编成改名文本输入/退格、R2 考试直读、输入就绪信号）。"""
        caps: set[str] = set()
        if self._last_status:
            raw_caps = self._last_status.get("capabilities")
            if isinstance(raw_caps, list):
                caps.update(str(c) for c in raw_caps)
            if (
                self._last_status.get("inputReady") is True
                or self._last_status.get("virtualInputReady") is True
                or self._last_status.get("virtualInputHooks") is True
            ):
                caps.add("virtual_input")
            if self._last_status.get("textInputReady") is True:
                caps.update({"input_text", "input_backspace"})
        try:
            tools_resp = self._get_json("/tools", allow_retry=False)
            tools = tools_resp.get("tools") if isinstance(tools_resp, dict) else None
            if isinstance(tools, list):
                for item in tools:
                    name = str(item.get("name") or "") if isinstance(item, dict) else ""
                    if name in ("base.tap", "base.swipe"):
                        caps.add(name)
                    if name in ("input.text", "base.input_text", "formation.rename_text"):
                        caps.add("input_text")
                    if name in ("input.backspace", "base.input_backspace", "formation.rename_backspace"):
                        caps.add("input_backspace")
                    if name in ("exam.state", "exam.r2_snapshot", "battle.state"):
                        caps.update({"exam_direct_state", "r2_exam_direct"})
        except GakuDeviceError:
            pass
        self._capabilities = caps
        return set(caps)

    def connect(self) -> None:
        """连接并校验插件健康与会话归属。重连同一会话时保留已有冻结状态。"""
        health = self.fetch_health()
        status = self.fetch_status()
        if status.get("runtimeReady") is False:
            raise PluginNotReadyError("GakuAutoTools 插件尚未就绪（runtimeReady=false）", details=status)
        if status.get("windowFound") is False:
            raise PluginNotReadyError("GakuAutoTools 未找到游戏窗口（windowFound=false）", details=status)
        if health.get("ok") is False:
            raise PluginNotReadyError("GakuAutoTools /health 返回未就绪", details=health)
        self._connected = True
        self.probe_capabilities()
        if self._lease_check is None:
            self.apply_window_preferences()

    def apply_window_preferences(self) -> None:
        if self._keep_bottom is not None and not self.is_input_frozen:
            with contextlib.suppress(GakuDeviceError):
                self.set_keep_bottom(self._keep_bottom)

    def close(self) -> None:
        """仅释放本地连接，绝不退出游戏。冻结状态按会话保留。"""
        self._connected = False
        self._invalidate_cached_frame()

    def alive(self) -> bool:
        """游戏进程和插件是否仍在线且归属同一会话。"""
        try:
            st = self.fetch_status()
            return st.get("runtimeReady", True) is not False and st.get("windowFound", True) is not False
        except (GakuDeviceError, GakuConnectionLost):
            return False

    def diagnose_readiness(self) -> ReadinessReport:
        """分别报告插件健康、UI 树、首帧与虚拟输入就绪状态。"""
        report = ReadinessReport()
        try:
            health = self.fetch_health()
            status = self.fetch_status()
            report.plugin_healthy = (
                health.get("ok") is True
                and status.get("runtimeReady") is True
                and status.get("ok", True) is True
                and status.get("version") == "0.2.0-candidate"
                and health.get("version", status.get("version")) == status.get("version")
                and status.get("plugin", "gaku.autotools") == "gaku.autotools"
            )
            report.window_found = status.get("windowFound") is True
            report.session_bound = self._bound_identity is not None and (
                self._bound_identity.is_bound() or not self._require_identity
            )
            report.version = str(status.get("version") or status.get("pluginVersion") or "")
            cw = _parse_optional_int(status.get("clientWidth"))
            ch = _parse_optional_int(status.get("clientHeight"))
            if cw and ch:
                report.client_size = (cw, ch)
            caps = self.probe_capabilities()
            declared = status.get("capabilities")
            report.virtual_input_ready = (
                status.get("virtualInputReady") is True
                and status.get("virtualInputHooks", True) is True
                and isinstance(declared, list)
                and {"present_capture", "unity_ui_snapshot", "virtual_input", "virtual_input_ready_signal"}.issubset(
                    str(c) for c in declared
                )
                and {"base.tap", "base.swipe"} <= caps
            )
            report.text_input_ready = {"input_text", "input_backspace"}.issubset(caps)
        except (GakuDeviceError, GakuConnectionLost) as exc:
            report.errors.append(f"status:{exc.code.value}:{exc}")
            return report

        try:
            snap = self.ui_snapshot(include_buttons=True, timeout_ms=2000)
            report.ui_readable = snap.get("ok", True) is True and any(
                isinstance(snap.get(key), str) and snap[key].strip() for key in ("topScreen", "activeScene")
            )
        except (GakuDeviceError, GakuConnectionLost) as exc:
            report.errors.append(f"ui:{exc.code.value}:{exc}")

        try:
            _img, meta = self._grab_raw_bgr(update_screen=False)
            LogicalScreen().frame(_img)
            report.first_frame_valid = meta.native_size == meta.client_size == report.client_size
            report.frame_source = meta.frame_source
        except (DeviceUnavailable, GakuConnectionLost) as exc:
            report.errors.append(f"frame:{exc}")

        return report

    # ------------------------------------------------------------------ 抓帧与坐标
    def _is_window_minimized(self, status_payload: dict[str, Any] | None) -> bool:
        if not isinstance(status_payload, dict):
            return False
        if status_payload.get("windowMinimized") is True:
            return True
        wg = status_payload.get("windowGuard")
        if isinstance(wg, dict) and wg.get("unityMinimized") is True:
            return True
        cw = _parse_optional_int(status_payload.get("clientWidth"))
        ch = _parse_optional_int(status_payload.get("clientHeight"))
        return (cw is not None and cw <= 0) or (ch is not None and ch <= 0)

    def _is_live_transition_context(self) -> bool:
        scene = self._last_active_scene.lower()
        if "live" in scene:
            return True
        if (
            self._last_live_seen_at is not None
            and (self._clock() - self._last_live_seen_at) <= DEFAULT_LIVE_CONTEXT_TTL_S
        ):
            return True
        if self._last_frame_meta is not None and self._last_frame_meta.orientation == "landscape":
            return True
        # 只读查询一次 UI 快照，确认是否已进入 LIVE 场景
        try:
            snap = self.ui_snapshot(include_buttons=False, timeout_ms=1000)
            if isinstance(snap, dict):
                active_scene = str(snap.get("activeScene") or "")
                if active_scene:
                    self._last_active_scene = active_scene
                if "live" in active_scene.lower():
                    self._last_live_seen_at = self._clock()
                    return True
        except (GakuDeviceError, GakuConnectionLost):
            pass
        return False

    def _grab_raw_bgr(self, *, update_screen: bool = True) -> tuple[np.ndarray, FrameMeta]:
        status_payload = self.fetch_status()
        if self._is_window_minimized(status_payload):
            if update_screen:
                self._invalidate_cached_frame()
                self._was_minimized = True
            raise FrameValidationError(
                "游戏窗口已最小化或客户区不可用",
                details={"kind": "window_minimized", "minimized": True},
            )
        status_cw = _parse_optional_int(status_payload.get("clientWidth"))
        status_ch = _parse_optional_int(status_payload.get("clientHeight"))
        client_size = (status_cw, status_ch) if status_cw and status_ch else None

        http_status, headers, raw = self._read_request("/frame.raw")
        if http_status >= 400:
            err_kind = "capture_503" if http_status == 503 else "capture_http_error"
            if http_status == 503 and raw:
                low_body = raw.decode("utf-8", errors="ignore").lower()
                if "minimized" in low_body or "client rect" in low_body:
                    if update_screen:
                        self._invalidate_cached_frame()
                        self._was_minimized = True
                    err_kind = "window_minimized"
            raise FrameValidationError(
                f"/frame.raw 返回 HTTP {http_status}",
                details={"status": http_status, "kind": err_kind},
            )

        fmt = (headers.get("x-frame-format") or "").strip().lower()
        if fmt != "bgr24":
            raise FrameValidationError(
                f"帧格式不是 bgr24：收到 {fmt!r}",
                details={"format": fmt, "kind": "corrupt_frame"},
            )
        w = _parse_optional_int(headers.get("x-frame-width"))
        h = _parse_optional_int(headers.get("x-frame-height"))
        if not w or not h or w <= 0 or h <= 0:
            raise FrameValidationError(
                f"帧尺寸非法：{headers.get('x-frame-width')!r}x{headers.get('x-frame-height')!r}",
                details={"kind": "corrupt_frame"},
            )
        expected_bytes = w * h * 3
        if len(raw) != expected_bytes:
            raise FrameValidationError(
                f"BGR24 帧字节长度不匹配：收到 {len(raw)}，应为 {expected_bytes}（{w}x{h}x3）",
                details={"got": len(raw), "expected": expected_bytes, "width": w, "height": h, "kind": "corrupt_frame"},
            )

        # 校验帧响应头中的可选会话身份（防止状态与帧跨进程错配或 PID 复用）
        hdr_pid = _parse_optional_int(headers.get("x-game-pid") or headers.get("x-process-id"))
        hdr_start = (headers.get("x-process-start-time") or headers.get("x-start-time") or "").strip() or None
        hdr_root = normalize_install_dir(headers.get("x-game-root") or headers.get("x-install-dir"))
        if hdr_pid is not None or hdr_start is not None or hdr_root:
            hdr_ident = SessionIdentity(pid=hdr_pid, start_time=hdr_start, install_dir=hdr_root)
            if self._bound_identity is not None and not self._bound_identity.matches(hdr_ident):
                self._invalidate_cached_frame()
                raise SessionMismatchError(
                    f"帧响应归属进程不匹配：绑定 {self._bound_identity.session_key}，帧 {hdr_ident.session_key}"
                )

        # 校验客户区尺寸与抓帧尺寸是否一致（DPI / 全屏裁切变化）
        hdr_cw = _parse_optional_int(headers.get("x-client-width"))
        hdr_ch = _parse_optional_int(headers.get("x-client-height"))
        if hdr_cw and hdr_ch:
            client_size = (hdr_cw, hdr_ch)

        frame_source = (headers.get("x-frame-source") or "unknown").strip()
        unity_frame = _parse_optional_int(headers.get("x-unity-frame"))
        frame_hash = _frame_digest(raw)

        img = np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3)).copy()
        if not img.any():
            raise FrameValidationError("抓到全黑帧（像素全为 0）", details={"kind": "black_frame"})

        prev_meta = self._last_frame_meta
        is_duplicate = False
        if prev_meta is not None and prev_meta.session_key == self.session_key:
            if unity_frame is not None and prev_meta.unity_frame is not None:
                is_duplicate = unity_frame == prev_meta.unity_frame
            else:
                is_duplicate = frame_hash == prev_meta.frame_hash

        # 检测帧来源或客户区几何变化 -> 废弃旧坐标映射
        geometry_changed = False
        if self._last_frame_source is not None and frame_source != self._last_frame_source:
            geometry_changed = True
        if self._last_client_size is not None and client_size is not None and client_size != self._last_client_size:
            geometry_changed = True
        if update_screen and geometry_changed:
            self._invalidate_cached_frame()

        meta = FrameMeta(
            native_size=(w, h),
            logical_size=(1280, 720) if w > h else (720, 1280),
            client_size=client_size,
            orientation="landscape" if w > h else "portrait",
            frame_source=frame_source,
            unity_frame=unity_frame,
            session_key=self.session_key,
            captured_at=self._clock(),
            frame_hash=frame_hash,
            is_duplicate=is_duplicate,
        )
        if update_screen:
            self._last_frame_source = frame_source
            self._last_client_size = client_size
            self._last_frame_meta = meta
            if w > h:
                self._last_live_seen_at = meta.captured_at
            self._was_minimized = False
            self._frame_seq += 1
            self._safety.record_observation(
                f"frame-{self._frame_seq}",
                frame_seq=unity_frame,
                frame_hash=frame_hash,
                geometry_changed=geometry_changed,
            )
        return img, meta

    def screenshot(self) -> np.ndarray:
        """抓取 BGR24 原生帧并经 LogicalScreen 转为逻辑分辨率 BGR 帧。"""
        if not self._connected:
            self.connect()

        def grab() -> np.ndarray:
            retries_503 = 0
            black_started_at: float | None = None
            in_live_black: bool | None = None
            while True:
                try:
                    img, _meta = self._grab_raw_bgr(update_screen=True)
                    return img
                except FrameValidationError as exc:
                    kind = exc.details.get("kind")
                    if kind == "capture_503" and retries_503 < self._capture_503_retries:
                        retries_503 += 1
                        self._sleep(DEFAULT_CAPTURE_503_POLL_S)
                        continue
                    if kind == "capture_503":
                        raise FrameValidationError(
                            f"/frame.raw 持续返回 HTTP 503（已只读重查 {retries_503} 次）",
                            details={"status": 503, "kind": "capture_503_exhausted", "retries": retries_503},
                        ) from exc
                    if kind == "black_frame":
                        if in_live_black is None:
                            in_live_black = self._is_live_transition_context()
                        now = self._clock()
                        if black_started_at is None:
                            black_started_at = now
                        waited = now - black_started_at
                        if not in_live_black:
                            if waited < self._non_live_black_wait_s:
                                self._sleep(DEFAULT_LIVE_BLACK_POLL_S)
                                continue
                            raise FrameValidationError(
                                "抓到全黑帧（像素全为 0，非已确认 LIVE 转场）",
                                details={"kind": "black_frame_outside_live", "waited_s": round(waited, 2)},
                            ) from exc
                        if waited < self._live_black_wait_s:
                            self._sleep(DEFAULT_LIVE_BLACK_POLL_S)
                            continue
                        raise FrameValidationError(
                            f"LIVE 转场全黑帧等待超时（持续 {waited:.1f}s 全黑）",
                            details={"kind": "black_frame_live_timeout", "waited_s": round(waited, 2)},
                        ) from exc
                    raise

        logical = settled_frame(grab, self._screen, sleep=self._sleep, clock=self._clock)
        self._last_frame_img = logical
        return logical

    def preview_screenshot(self) -> tuple[np.ndarray, FrameMeta]:
        """只读预览：仅查询现有会话，不激活窗口、不抢占输入锁、不解除或触发输入冻结。"""
        raw_img, meta = self._grab_raw_bgr(update_screen=False)
        preview_screen = LogicalScreen()
        logical = preview_screen.frame(raw_img)
        return logical, meta

    def ui_snapshot(
        self,
        *,
        text_filter: str = "",
        include_buttons: bool = True,
        timeout_ms: int = 3000,
    ) -> dict[str, Any]:
        """读取 Unity UI 树快照（只读操作，输入冻结期间仍可用于核验）。"""
        query = urlencode(
            {
                "filter": text_filter,
                "includeButtons": "1" if include_buttons else "0",
                "timeoutMs": str(max(500, min(10000, int(timeout_ms)))),
            }
        )
        snap = self._get_json(f"/ui/snapshot?{query}")
        if isinstance(snap, dict):
            if self._bound_identity is not None and any(
                k in snap
                for k in (
                    "pid",
                    "processId",
                    "gamePid",
                    "processStartTime",
                    "startTime",
                    "sessionStartTime",
                    "gameRoot",
                    "installDir",
                    "gameDir",
                )
            ):
                snap_ident = _identity_from_status(snap)
                if not self._bound_identity.matches(snap_ident):
                    self._invalidate_cached_frame()
                    raise SessionMismatchError(
                        f"UI 快照归属不匹配：绑定 {self._bound_identity.session_key}，快照 {snap_ident.session_key}"
                    )
            active_scene = str(snap.get("activeScene") or "")
            if active_scene:
                self._last_active_scene = active_scene
                if "live" in active_scene.lower():
                    self._last_live_seen_at = self._clock()
        return snap

    def client_to_logical(self, cx: float, cy: float) -> tuple[int, int]:
        """将原生客户区像素坐标转换为逻辑坐标（720x1280 或 1280x720）。"""
        if self._screen.native is None:
            raise GeometryChangedError("尚未抓帧，无法执行客户区到逻辑坐标转换")
        w, h = self._screen.native
        x0, y0, cw, ch = self._screen.crop or (0, 0, w, h)
        lw, lh = (1280, 720) if cw > ch else (720, 1280)
        lx = round((cx - x0) * lw / cw)
        ly = round((cy - y0) * lh / ch)
        return min(lw - 1, max(0, lx)), min(lh - 1, max(0, ly))

    def _logical_to_verified_client(self, x: int, y: int) -> tuple[int, int]:
        """将逻辑坐标反算为客户区像素，并核对当前客户区与抓帧尺寸是否一致。"""
        if self._screen.native is None or self._last_frame_meta is None:
            raise GeometryChangedError("当前会话缺少有效截图映射，请重新抓帧定位")
        status = self.fetch_status()
        if self._is_window_minimized(status):
            self._invalidate_cached_frame()
            self._was_minimized = True
            raise GeometryChangedError(
                "游戏窗口已最小化或客户区不可用，已作废旧坐标并拒绝发送输入",
                details={"kind": "window_minimized"},
            )
        cw = _parse_optional_int(status.get("clientWidth"))
        ch = _parse_optional_int(status.get("clientHeight"))
        fw, fh = self._screen.native
        if cw and ch and (cw, ch) != (fw, fh):
            # 客户区与抓帧尺寸不一致（DPI 变更 / 窗口缩放 / 全屏裁切条）→ 作废旧坐标
            self._invalidate_cached_frame()
            raise GeometryChangedError(
                f"客户区尺寸 {cw}x{ch} 与抓帧尺寸 {fw}x{fh} 不一致，已废弃旧坐标，请重抓并重新定位",
                details={"client_size": (cw, ch), "frame_size": (fw, fh)},
            )
        return self._screen.to_native(x, y)

    # ------------------------------------------------------------------ 输入安全与冻结机制
    def _ensure_not_frozen(self, action_kind: str) -> None:
        frozen = self.frozen_action
        if frozen is not None:
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            raise InputFrozenError(
                f"会话自动输入已冻结（因 {frozen.kind} 结果不明：{frozen.reason}），拦截 {action_kind}，请玩家确认后恢复",
                outcome=InputOutcome.PRE_SEND_REJECTED,
                frozen_action=frozen,
            )

    def _freeze_session(self, action_kind: str, params: dict[str, Any], reason: str) -> FrozenAction:
        meta = self._last_frame_meta
        frozen = FrozenAction(
            kind=action_kind,
            params=dict(params),
            session_key=self.session_key,
            sent_at=self._clock(),
            pre_unity_frame=meta.unity_frame if meta else None,
            pre_frame_hash=meta.frame_hash if meta else None,
            reason=reason,
        )
        self._SESSION_FREEZES[self.session_key] = frozen
        self._last_outcome = InputOutcome.OUTCOME_UNKNOWN
        logger.error("会话 %s 输入结果不明，冻结全部自动输入：%s（%s）", self.session_key, action_kind, reason)
        return frozen

    def _post_input(self, path: str, action_kind: str, body: dict[str, Any]) -> dict[str, Any]:
        """经 InputSafetyController 统一许可与写前持久化后发送输入请求；绝不自动重试。"""
        if not self._connected:
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            raise PluginNotReadyError("设备未连接，拒绝发送输入")
        self._ensure_not_frozen(action_kind)

        guard_ok = (
            self._guard_active
            and not self._guard_consumed
            and (self._guard_allowed_kind is None or self._guard_allowed_kind == action_kind)
        )
        self._guard_consumed = True
        intent = InputIntent(
            kind=action_kind,  # type: ignore[arg-type]
            guard_approved=guard_ok,
            policy_revision=self._guard_policy_revision,
        )
        self._safety.bind(self._current_binding())
        permit = self._safety.issue_permit(intent, body)

        pre_send_exc: _PreSendTransportError | None = None
        device_ref = self

        class _SingleWriteTransport:
            def send(self, permit: InputPermit, payload: Mapping[str, Any]) -> InputDispatchOutcome:
                nonlocal pre_send_exc
                device_ref.input_send_count += 1
                try:
                    status, _headers, raw = device_ref._http.request(
                        "POST", path, body=dict(payload), timeout=device_ref.write_timeout
                    )
                except _PreSendTransportError as exc:
                    pre_send_exc = exc
                    return InputDispatchOutcome(
                        kind="not_sent",
                        reason=f"pre_send_transport:{exc}",
                        action_id=permit.action_id,
                    )
                except _PostSendTransportError as exc:
                    return InputDispatchOutcome(
                        kind="unknown",
                        reason=f"请求已发出但响应丢失/超时：{exc}",
                        action_id=permit.action_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    return InputDispatchOutcome(
                        kind="unknown",
                        reason=f"请求结果不明：{exc}",
                        action_id=permit.action_id,
                    )
                return classify_write_http_response(status, raw, action_id=permit.action_id, action_kind=action_kind)

        outcome = self._safety.dispatch(permit, body, _SingleWriteTransport())

        if pre_send_exc is not None:
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            self.input_send_history.append({"kind": action_kind, "outcome": InputOutcome.PRE_SEND_REJECTED.value})
            raise GakuConnectionLost(
                ErrorCode.CONNECTION_LOST,
                f"输入 {action_kind} 发送前连接失败（未发出）：{pre_send_exc}",
            ) from pre_send_exc

        if outcome.kind == "not_sent":
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            if outcome.reason == "input_frozen":
                frozen = self.frozen_action
                raise InputFrozenError(
                    f"会话自动输入已冻结，拦截 {action_kind}，请玩家确认后恢复",
                    outcome=InputOutcome.PRE_SEND_REJECTED,
                    frozen_action=frozen,
                )
            if outcome.reason in ("geometry_changed", "fresh_observation_required", "stale_frame"):
                raise GeometryChangedError(
                    f"输入 {action_kind} 观测依据已失效（{outcome.reason}），请重新抓帧后再执行",
                    details={"reason": outcome.reason},
                )
            raise PluginNotReadyError(
                f"输入 {action_kind} 被本地安全门控拒绝（{outcome.reason}）",
                details={"reason": outcome.reason},
            )

        if outcome.kind == "rejected":
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            status = outcome.http_status or 0
            if status in (401, 403):
                raise TokenRejectedError(f"输入 {action_kind} 发送前被拒绝（HTTP {status}）")
            if status == 404:
                raise CapabilityMissingError(path, f"插件不支持输入接口 {path}（HTTP 404）")
            if status in (400, 422):
                raise GakuDeviceError(ErrorCode.PLUGIN_NOT_READY, f"输入 {action_kind} 参数被拒绝（HTTP {status}）")
            raise PluginNotReadyError(f"插件在执行前拒绝了 {action_kind}：{outcome.reason}")

        if outcome.kind == "unknown":
            self._last_outcome = InputOutcome.OUTCOME_UNKNOWN
            self.input_send_history.append({"kind": action_kind, "outcome": InputOutcome.OUTCOME_UNKNOWN.value})
            frozen = self.frozen_action or self._freeze_session(action_kind, body, outcome.reason)
            logger.error(
                "会话 %s 输入结果不明，冻结全部自动输入：%s（%s）", self.session_key, action_kind, outcome.reason
            )
            raise InputFrozenError(
                f"输入 {action_kind} 可能已发出但结果不明，已冻结该会话全部自动输入：{outcome.reason}",
                outcome=InputOutcome.OUTCOME_UNKNOWN,
                frozen_action=frozen,
            )

        self._last_outcome = InputOutcome.SUBMITTED
        self.input_send_history.append({"kind": action_kind, "outcome": InputOutcome.SUBMITTED.value})
        self._invalidate_cached_frame()
        return dict(outcome.payload) if isinstance(outcome.payload, Mapping) else {}

    def verify_frozen_outcome(
        self,
        check_changed: Callable[[np.ndarray, FrameMeta], bool],
        *,
        timeout_s: float = DEFAULT_VERIFY_TIMEOUT_S,
        poll_s: float = DEFAULT_VERIFY_POLL_S,
    ) -> tuple[np.ndarray, FrameMeta]:
        """未冻结时返回当前截图。冻结时立即抛出 InputFrozenError，等待玩家确认恢复。

        画面可能在缓存截图与发送输入之间变化，抓帧序号也可独立递增。
        保留回调和轮询参数以兼容已有调用，当前协议下不调用回调或轮询。
        """
        del check_changed, timeout_s, poll_s
        frozen = self.frozen_action
        if frozen is not None:
            raise InputFrozenError(
                f"当前协议无法确认 {frozen.kind} 的执行结果，保持冻结，请玩家确认当前画面后恢复",
                outcome=InputOutcome.OUTCOME_UNKNOWN,
                frozen_action=frozen,
            )
        img = self.screenshot()
        assert self._last_frame_meta is not None
        return img, self._last_frame_meta

    def confirm_manual_recovery(
        self,
        action_id: str,
        *,
        confirmed_by: str = "player",
        allow_instance_mismatch: bool = False,
    ) -> RecoveryOutcome:
        """玩家确认恢复后解除冻结，并作废旧截图与坐标，要求重新读取当前状态。"""
        if not isinstance(action_id, str) or not action_id.strip():
            raise InputFrozenError(
                "人工恢复确认未通过（action_id_mismatch），保持冻结状态",
                outcome=InputOutcome.OUTCOME_UNKNOWN,
                frozen_action=self.frozen_action,
            )
        rec = self._safety.refresh_pending()
        outcome = RecoveryOutcome(
            cleared=True,
            require_fresh_observation=True,
            reason="manual_recovery_confirmed",
        )
        if rec is not None:
            outcome = self._safety.confirm_recovery(
                self._current_binding(),
                ManualRecoveryConfirmation(
                    action_id=action_id,
                    confirmed_by=confirmed_by,
                    confirmed=True,
                    allow_instance_mismatch=allow_instance_mismatch,
                ),
            )
            if not outcome.cleared:
                raise InputFrozenError(
                    f"人工恢复确认未通过（{outcome.reason}），保持冻结状态",
                    outcome=InputOutcome.OUTCOME_UNKNOWN,
                    frozen_action=self.frozen_action,
                )
        else:
            keys = self._matching_freeze_keys()
            if keys:
                if not confirmed_by.strip():
                    raise InputFrozenError(
                        "人工恢复确认未通过（missing_confirmer），保持冻结状态",
                        outcome=InputOutcome.OUTCOME_UNKNOWN,
                        frozen_action=self.frozen_action,
                    )
                expected_id = next((self._FREEZE_ACTION_IDS.get(k) for k in keys if self._FREEZE_ACTION_IDS.get(k)), "")
                if expected_id and action_id != expected_id:
                    raise InputFrozenError(
                        "人工恢复确认未通过（action_id_mismatch），保持冻结状态",
                        outcome=InputOutcome.OUTCOME_UNKNOWN,
                        frozen_action=self.frozen_action,
                    )
        self._clear_matching_freezes()
        self._invalidate_cached_frame()
        return outcome

    @classmethod
    def clear_all_freezes(cls) -> None:
        """测试清理用：清空所有会话冻结记录。"""
        cls._SESSION_FREEZES.clear()
        cls._FREEZE_ACTION_IDS.clear()

    # ------------------------------------------------------------------ 统一输入方法
    def tap(self, x: int, y: int, *, hold_ms: int = DEFAULT_TAP_HOLD_MS) -> None:
        self._ensure_not_frozen("tap")
        nx, ny = self._logical_to_verified_client(x, y)
        self._post_input(
            "/input/tap",
            "tap",
            {"x": int(nx), "y": int(ny), "holdMs": int(hold_ms), "activate": self._activate},
        )

    def swipe(self, x1: int, y1: int, x2: int, y2: int, *, duration: float = 0.3, hold: float = 0.0) -> None:
        self._ensure_not_frozen("swipe")
        nx1, ny1 = self._logical_to_verified_client(x1, y1)
        nx2, ny2 = self._logical_to_verified_client(x2, y2)
        self._post_input(
            "/input/swipe",
            "swipe",
            {
                "x1": int(nx1),
                "y1": int(ny1),
                "x2": int(nx2),
                "y2": int(ny2),
                "durationMs": max(1, round(float(duration) * 1000)),
                "holdMs": max(0, round(float(hold) * 1000)),
                "fps": DEFAULT_SWIPE_FPS,
                "activate": self._activate,
            },
        )

    def type_text(self, text: str) -> None:
        """受限的编成改名文本输入（由上游候选发布包提供，v0.1.0 基线不支持时报错）。"""
        self._ensure_not_frozen("type_text")
        if not text:
            return
        if not all(ch.isascii() and (ch.isalnum() or ch == " ") for ch in text):
            raise ValueError(f"编成名称只允许 ASCII 字母、数字和空格：{text!r}")
        if not self._connected:
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            raise PluginNotReadyError("设备未连接，拒绝发送输入")
        self.fetch_status()
        self._post_input("/input/text", "type_text", {"text": text, "activate": False})

    def backspace(self, n: int = 1) -> None:
        """受限的编成改名退格（由上游候选发布包提供，v0.1.0 基线不支持时报错）。"""
        self._ensure_not_frozen("backspace")
        count = max(0, int(n))
        if count == 0:
            return
        if not self._connected:
            self._last_outcome = InputOutcome.PRE_SEND_REJECTED
            raise PluginNotReadyError("设备未连接，拒绝发送输入")
        self.fetch_status()
        self._post_input("/input/backspace", "backspace", {"count": count, "activate": False})

    def _check_auxiliary_write(self) -> None:
        if self._lease_check is not None:
            self.fetch_status()
            self._ensure_not_frozen("window")
            if not self._lease_check():
                raise PluginNotReadyError("DMM 窗口操作缺少有效目录租约")

    def set_keep_bottom(self, enabled: bool) -> dict[str, Any]:
        """显式设置窗口置底守护（keepBottom），绝不解除已有的输入冻结。"""
        self._ensure_not_frozen("window_guard")
        if not self._connected:
            raise PluginNotReadyError("设备未连接，无法切换 keepBottom")
        self._check_auxiliary_write()
        status, _headers, raw = self._http.request(
            "POST",
            "/window/guard",
            body={"keepBottom": bool(enabled)},
            timeout=self.write_timeout,
        )
        if status in (401, 403):
            raise TokenRejectedError(f"/window/guard 令牌被拒绝（HTTP {status}）")
        if status == 404:
            raise CapabilityMissingError("/window/guard", "插件不支持 /window/guard")
        if status >= 400:
            raise PluginNotReadyError(f"/window/guard 返回 HTTP {status}")
        self._keep_bottom = bool(enabled)
        return json.loads(raw.decode("utf-8")) if raw else {}

    def set_input_guard(self, enabled: bool) -> dict[str, Any]:
        """开关 Unity 线程上的物理鼠标抑制（自动任务开启，人工接管关闭）。"""
        self._ensure_not_frozen("input_guard")
        if not self._connected:
            raise PluginNotReadyError("设备未连接，无法切换 input guard")
        self._check_auxiliary_write()
        status, _headers, raw = self._http.request(
            "POST",
            "/input/guard",
            body={"enabled": bool(enabled)},
            timeout=self.write_timeout,
        )
        if status in (401, 403):
            raise TokenRejectedError(f"/input/guard 令牌被拒绝（HTTP {status}）")
        if status == 404:
            raise CapabilityMissingError("/input/guard", "插件不支持 /input/guard")
        if status >= 400:
            raise PluginNotReadyError(f"/input/guard 返回 HTTP {status}")
        return json.loads(raw.decode("utf-8")) if raw else {}

    def fit_window(self) -> tuple[tuple[int, int] | None, tuple[int, int]]:
        """通过 GakuAutoTools /window/fit 适配 9:16 窗口，作废旧坐标并重抓帧校验尺寸。"""
        self._ensure_not_frozen("window_fit")
        if not self._connected:
            self.connect()
        before_status = self.fetch_status()
        bw = _parse_optional_int(before_status.get("clientWidth"))
        bh = _parse_optional_int(before_status.get("clientHeight"))
        before = (bw, bh) if bw and bh else None

        self._check_auxiliary_write()
        status_code, _headers, _raw = self._http.request(
            "POST",
            "/window/fit",
            body={},
            timeout=self.write_timeout,
        )
        if status_code in (401, 403):
            raise TokenRejectedError(f"/window/fit 令牌被拒绝（HTTP {status_code}）")
        if status_code == 404:
            raise CapabilityMissingError("/window/fit", "插件不支持 /window/fit")
        if status_code >= 400:
            raise PluginNotReadyError(f"/window/fit 返回 HTTP {status_code}")

        self._invalidate_cached_frame()
        self._sleep(0.25)
        self.screenshot()
        meta = self._last_frame_meta
        if meta is not None and meta.client_size is not None and meta.client_size != meta.native_size:
            self._sleep(0.25)
            self._invalidate_cached_frame()
            self.screenshot()
            meta = self._last_frame_meta
        if meta is None:
            raise FrameValidationError("/window/fit 后未能抓取到有效帧")
        after = meta.client_size or meta.native_size
        if meta.client_size is not None and meta.client_size != meta.native_size:
            raise GeometryChangedError(
                f"/window/fit 后客户区尺寸 {meta.client_size} 与抓帧原生尺寸 {meta.native_size} 不一致",
                details={"client_size": meta.client_size, "native_size": meta.native_size},
            )
        return before, after
