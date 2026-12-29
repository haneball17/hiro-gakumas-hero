"""ExamStateSource 默认实现：画面识别 + 状态机记账（confidence = "screen"，牌库顺序未知）。

流程：识别层读整帧（hiro.vision.hif.read_hif_exam）→ Observation → reduce → GameState.exam（契约字段）→ BattleState。
- 读不到的字段保持 None，BattleState / 提示词标「未识别」，不猜。
- 识别给的手牌与执行器定位的手牌（frame.cards，点击用）张数相同时用识别的（带强化次数）；张数对不上时退回执行器的读数。
- 过场白光帧（识别 hand_layout="overlay"，压暗的牌被抬亮、可打性不可信）：返回 (None, "hand_overlay")，执行器等稳重截。

frame 是执行器的帧对象（鸭子类型）：.img、.cards（每个有 .card / .available）、.drinks（[(饮料, 位置)]）、
.remaining / .hp / .genki，可选 .hand（识别层单独读出的手牌）和 .hand_views()。
"""

from __future__ import annotations

import contextlib
import time
from typing import Any

from hiro.brain.cards import card_view, drink_view
from hiro.brain.state import REMAINING_MAX, BattleState, ExamMemory, exam_kwargs, plausible_remaining

OVERLAY_LAYOUTS = ("overlay",)


def read_screen(img, *, skip_fields: frozenset[str] = frozenset()) -> dict:
    """识别层的考试读数；识别异常不能打断考试，返回 {error}，observation 会把它记进 field_meta。"""
    try:
        from hiro.vision.hif import read_hif_exam
    except ImportError as e:  # 识别层没装
        return {"error": f"识别层不可用：{e!r}"}
    try:
        if skip_fields:
            return read_hif_exam(img, skip_fields=skip_fields)
        return read_hif_exam(img)
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


def screen_fields(
    raw: dict,
    session=None,
    img=None,
    *,
    lock_fields: frozenset[str] = frozenset(),
    r2: dict[str, Any] | None = None,
    prepared_sources=None,
    sample_id: str | None = None,
    field_meta_overrides: dict[str, Any] | None = None,
) -> dict:
    """识别读数 → GameState.exam（契约字段）。有 session 时写进主循环状态，只取这一帧写进去的字段（旧值不冒充本帧读数）。"""
    if session is not None:
        import inspect

        params = inspect.signature(session.observe).parameters
        extra_kw: dict[str, Any] = {}
        if "lock_fields" in params:
            extra_kw["lock_fields"] = lock_fields
        if "prepared_sources" in params:
            extra_kw["prepared_sources"] = prepared_sources
        if "r2" in params:
            extra_kw["r2"] = r2
        if "sample_id" in params:
            extra_kw["sample_id"] = sample_id
        if field_meta_overrides and "field_meta_overrides" in params:
            extra_kw["field_meta_overrides"] = field_meta_overrides
        obs = session.observe(scene="HIF_EXAM", area="produce", img=img, fields=raw, **extra_kw)
        st = session.state
        return {
            k: v
            for k, v in (st.exam or {}).items()
            if (src := st.sources.get(f"exam.{k}")) is not None and src.seq == obs.seq
        }
    from hiro.contracts import GameState
    from hiro.loop.reduce import reduce
    from hiro.vision.observe import observation

    obs = observation(0, time.time(), "HIF_EXAM", raw, area="produce")
    if field_meta_overrides:
        obs.field_meta.update(field_meta_overrides)
    st = reduce(GameState(), obs)
    return dict(st.exam or {})


def hand_mismatch(a: list, b: list) -> list[str]:
    """张数相同时，两边卡 ID 不同的槽位（「识别名≠执行器名」）。"""
    return [
        f"{i}:{x.name}≠{y.name}"
        for i, (x, y) in enumerate(zip(a, b))
        if x.card_id and y.card_id and x.card_id != y.card_id
    ]


def gate_remaining(memory: ExamMemory, candidates: list, conflicts: list[str] | None = None) -> int | None:
    """本拍的剩余回合（N352）：候选依次是识别读数、执行器读数（Frame.remaining，识别读不到时原本就用它）。先取和上一次采信的
    （memory.last_remaining）相同或差 1 的；没有再取 plausible_remaining 放行的（上跳 = 新的一场、连续两拍对得上）。都不放行：本拍按
    未识别处理，沿用上一次的值，读数记进 memory.pending_remaining 等下一拍。12-15 job 1d2f 那一拍识别读成 1、执行器读的是 10，就取 10。
    超过 REMAINING_MAX 的候选当没读到；都没读到时 None（不猜）。

    上跳 2 以上的依据只有 (a)（上一次采信的 ≤ 2），不传 left_exam：一个 ExamMemory 只管一场考试（exec.exam.run_exam 每场
    brain.new_memory；结算页 ended / EXAM_END_PAGES 就退出循环；读回的记忆遇到画面剩余回合更大时丢掉重开；场次按审查日程面板改了也
    重开），考试循环里不会点再挑戦，进到下一场时 last_remaining 是 None、第一拍直接采信。所以同一个记忆里的上跳只可能是读错。"""
    seen = [c for i, c in enumerate(candidates) if c is not None and c not in candidates[:i]]
    over = [c for c in seen if c > REMAINING_MAX]
    seen = [c for c in seen if c <= REMAINING_MAX]
    if over and conflicts is not None:
        conflicts.append(f"剩余回合读数 {over} 超过任何模式的回合数上限 {REMAINING_MAX}，按未识别处理")
    if not seen:
        memory.unread_remaining += 1
        return None
    judged = [(c, *plausible_remaining(memory.last_remaining, c, memory.pending_remaining, resync=memory.resync_turn,
                                       unread=memory.unread_remaining)) for c in seen]  # fmt: skip
    rejected = [why for _, got, _, why in judged if got is None and why]
    for _, got, pending, why in sorted((j for j in judged if j[1] is not None), key=lambda j: j[3] is not None):
        memory.pending_remaining, memory.unread_remaining = pending, 0
        if conflicts is not None and (notes := [*rejected, why] if why else rejected):
            conflicts.append("；".join(notes) + f"；本拍采用 {got}")
        return got
    memory.pending_remaining = seen[0]
    if conflicts is not None and rejected:
        conflicts.append("；".join(rejected) + f"；本拍沿用 {memory.last_remaining}")
    return memory.last_remaining


def screen_state(memory: ExamMemory, profile, exam_fields: dict, frame=None, *, target_score: int | None = None,
                 conflicts: list[str] | None = None, atomic_r2: bool = False) -> BattleState:  # fmt: skip
    """GameState.exam（+ 执行器的帧）→ BattleState（截图来源）。atomic_r2=True 时三项数值已由 R2Selector 原子选定，
    不再单独对 remaining_turns 做 gate_remaining，避免拆组混源或把合成/直读值改成旧值/None。"""
    kw = exam_kwargs(exam_fields)
    if frame is not None:
        loc_hand = [
            card_view(i, c.card if c else None, available=bool(c and c.available)) for i, c in enumerate(frame.cards)
        ]
        recognized = exam_fields.get("hand") is not None and len(kw["hand"]) == len(loc_hand)
        if not recognized and getattr(frame, "hand", None) is not None:
            kw["hand"], recognized = frame.hand_views(), True
        if not recognized:
            if conflicts is not None:
                conflicts.append(
                    f"考试手牌：识别 {[c.name for c in kw['hand']]} ≠ 执行器 {[c.name for c in loc_hand]}，采用执行器（点击按它的槽位）"
                )
            kw["hand"] = loc_hand
            kw["drinks"] = [drink_view(i, dr) for i, (dr, _) in enumerate(frame.drinks)]
        else:
            if conflicts is not None and (diff := hand_mismatch(kw["hand"], loc_hand)):
                conflicts.append(f"考试手牌：识别与执行器不一致 {diff}，采用识别（执行器只用于点击位置）")
            if len(kw["drinks"]) != len(frame.drinks):
                kw["drinks"] = [drink_view(i, dr) for i, (dr, _) in enumerate(frame.drinks)]
        for k, v in (("hp", frame.hp), ("genki", frame.genki)):
            if kw[k] is None:
                kw[k] = v
    if not atomic_r2:
        kw["remaining_turns"] = gate_remaining(
            memory, [kw["remaining_turns"], getattr(frame, "remaining", None) if frame is not None else None], conflicts
        )
    elif kw["remaining_turns"] is None and frame is not None:
        kw["remaining_turns"] = getattr(frame, "remaining", None)
    memory.observe_turn(kw["remaining_turns"])
    return BattleState.build(memory, profile, target_score=target_score, source="screen", **kw)


class ScreenExamStateSource:
    """考试局面来源：画面识别 + Windows DMM H.I.F 本战 R2 首批三项数值直接读取与整组回退。"""

    def __init__(self):
        self.profile = None
        self.target_score: int | None = None
        self.session = None
        self.last_raw: dict | None = None
        self.exam_label: str | None = None
        self._r2_observer: Any = None
        self._r2_bridge: Any = None
        self._r2_provider: Any = None
        self._r2_decision_point: int = 0
        self._r2_fault_run_id: str | None = None
        self._r2_fault_injected: bool = False
        self._action_epoch: int = 0
        self.r2_stats: Any = None
        self.last_r2_resolution: Any = None

    def _resolve_r2_provider(self, ctx: dict[str, Any]) -> tuple[Any, str] | None:
        """解析当前会话的 GakuAutoTools R2 直接读取提供方（优先显式注入，其次当前激活的 DMM GakuAutoTools 设备）。"""
        explicit = ctx.get("direct_provider")
        if explicit is not None:
            return explicit, str(ctx.get("session_key") or getattr(explicit, "session_key", "dmm-direct"))
        from hiro.devices import active

        raw_dev = getattr(active.current(), "raw_device", None)
        if getattr(raw_dev, "name", None) != "dmm-gakuautotools":
            return None
        from hiro.devices.gaku_autotools import GakuAutoToolsDevice

        if isinstance(raw_dev, GakuAutoToolsDevice):
            return raw_dev, raw_dev.session_key
        return None

    @property
    def r2_active(self) -> bool:
        return self._r2_observer is not None

    def begin(self, context: dict[str, Any]) -> None:
        ctx = context or {}
        self.profile = ctx.get("profile")
        self.target_score = ctx.get("target_score")
        self.session = ctx.get("session")
        if self.session is not None and callable(getattr(self.session, "clear_sample_cache", None)):
            self.session.clear_sample_cache()
        self.exam_label = ctx.get("exam")
        self._r2_observer = None
        self._r2_provider = None
        self._r2_decision_point = 0
        self._action_epoch = 0
        self._r2_bridge = None
        self.r2_stats = self.last_r2_resolution = self.last_raw = None
        if str(self.exam_label).split("#", 1)[0].strip().lower() != "r2":
            return
        from hiro.state.modes import family

        produce = getattr(getattr(self.session, "state", None), "produce", None) or {}
        if family(produce.get("mode")) not in (None, "hif"):
            return
        resolved = self._resolve_r2_provider(ctx)
        if resolved is None:
            return
        from uuid import uuid4

        from hiro.devices.exam_direct import (
            HifR2DirectObserver,
            R2SourceStats,
            is_r2_fault_consumed,
            r2_fault_run_id,
        )
        from hiro_local.bridge.exam_r2 import R2ExamBridge

        self._r2_fault_run_id = r2_fault_run_id()
        self._r2_fault_injected = is_r2_fault_consumed(run_id=self._r2_fault_run_id, session=self.session)
        self.r2_stats = R2SourceStats()
        self._r2_provider, session_key = resolved
        self._r2_observer = HifR2DirectObserver(
            session_key=session_key,
            exam_id=f"{self.exam_label}:{uuid4().hex}",
            exam_label=str(self.exam_label),
            dual_compare=ctx.get("dual_compare"),
        )
        self._r2_bridge = R2ExamBridge(selector=self._r2_observer._selector)

    def _provider_capabilities(self) -> frozenset[str] | None:
        provider = self._r2_provider
        if provider is None:
            return None
        raw_caps = getattr(provider, "_capabilities", None)
        probe_caps = getattr(provider, "probe_capabilities", None)
        if isinstance(raw_caps, (set, frozenset, list, tuple)):
            return frozenset(str(c) for c in raw_caps)
        if callable(probe_caps):
            try:
                probed = probe_caps()
                if isinstance(probed, (set, frozenset, list, tuple)):
                    return frozenset(str(c) for c in probed)
            except Exception:  # noqa: BLE001
                return None
        return None

    def _check_provider_identity(self, obs: Any) -> None:
        from hiro.devices.gaku_autotools import SessionMismatchError
        from hiro_local_core import parse_session_key_identity

        provider = self._r2_provider
        prov_key = getattr(provider, "session_key", None)
        if not prov_key or not obs.session_key:
            return
        cur_id = parse_session_key_identity(str(prov_key))
        bound_id = parse_session_key_identity(str(obs.session_key))
        if cur_id is not None and bound_id is not None:
            if not bound_id.matches(cur_id):
                raise SessionMismatchError(
                    f"R2 会话归属切换：期望 {obs.session_key}，当前 {prov_key}",
                    details={"expected": obs.session_key, "observed": str(prov_key)},
                )
            merged = bound_id.merge(cur_id)
            if merged.session_key != obs.session_key:
                obs.session_key = merged.session_key
                obs._selector.binding_key = merged.session_key
        elif str(prov_key) != str(obs.session_key):
            raise SessionMismatchError(
                f"R2 会话键不一致：期望 {obs.session_key}，当前 {prov_key}",
                details={"expected": obs.session_key, "observed": str(prov_key)},
            )

    def _raw_r2_fetch(self, decision_point: int) -> Any:
        from hiro.devices.base import DeviceGone
        from hiro.devices.exam_direct import DirectExamSnapshot
        from hiro.devices.gaku_autotools import InputFrozenError, SessionMismatchError
        from hiro_local.gaku_client.transport import parse_identity_from_status
        from hiro_local_core import parse_session_key_identity

        provider = self._r2_provider
        if provider is None or self._r2_observer is None:
            return None
        self._check_provider_identity(self._r2_observer)
        try:
            if callable(provider):
                got = provider(decision_point)
            elif hasattr(provider, "ui_snapshot"):
                got = provider.ui_snapshot(include_buttons=False, timeout_ms=2000)
            else:
                return None
        except (InputFrozenError, DeviceGone):
            raise
        except Exception:  # noqa: BLE001
            return None
        self._check_provider_identity(self._r2_observer)
        if isinstance(got, dict) and any(
            k in got for k in ("pid", "processId", "gamePid", "processStartTime", "startTime", "gameRoot", "installDir")
        ):
            bound_id = parse_session_key_identity(str(self._r2_observer.session_key))
            obs_id = parse_identity_from_status(got)
            if bound_id is not None and not bound_id.matches(obs_id):
                raise SessionMismatchError(
                    f"R2 快照进程身份不匹配：期望 {bound_id.session_key}，收到 {obs_id.session_key}"
                )
        if isinstance(got, DirectExamSnapshot):
            from hiro_local_core.contracts import DecisionPoint

            pt = DecisionPoint(
                binding_key=got.session_key,
                exam_id=got.exam_id,
                decision_id=got.decision_point,
                sample_id=f"dp:{decision_point}",
            )
            return self._r2_observer._to_sample(got, point=pt)
        return got

    def _apply_fault_hook(self, sample: Any, decision_point: int, eligible: bool) -> Any:
        from dataclasses import replace

        from hiro.devices.exam_direct import maybe_inject_r2_fault

        if sample is None:
            return None
        snap = self._r2_observer._to_snapshot(sample) if hasattr(self._r2_observer, "_to_snapshot") else None
        if snap is None:
            from hiro.devices.exam_direct import DirectExamSnapshot

            snap = DirectExamSnapshot(
                session_key=sample.point.binding_key,
                exam_id=sample.point.exam_id,
                decision_point=sample.point.decision_id,
                snapshot_seq=sample.snapshot_seq,
                remaining_turns=sample.remaining_turns,
                hp=sample.hp,
                score=sample.score,
                stable=sample.stable,
                occluded=sample.occluded,
                modal_open=sample.modal_open,
                source_kind=sample.source_kind,
                state_seq=sample.state_seq,
                exam_instance_id=sample.exam_instance_id,
                action_reflected=sample.action_reflected,
                available=sample.available,
            )
        was_injected = self._r2_fault_injected
        patched, self._fault_injected_next = maybe_inject_r2_fault(
            snap,
            decision_point=decision_point,
            already_injected=self._r2_fault_injected,
            eligible=eligible,
            run_id=self._r2_fault_run_id,
            session=self.session,
        )
        self._r2_fault_injected = self._fault_injected_next
        if not was_injected and self._r2_fault_injected and self.session is not None and hasattr(self.session, "note"):
            self.session.note(
                f"R2 受控单次故障注入触发（dp={decision_point}，run_id={self._r2_fault_run_id or 'session'}）"
            )
        if patched is None:
            return None
        return replace(
            sample,
            remaining_turns=patched.remaining_turns,
            hp=patched.hp,
            score=patched.score,
        )

    def prepare_frame(self, frame: Any, *, allow_retry: bool = True) -> Any:
        """在 exec/exam.py 的进度更新、恢复记忆判断和首次记账之前集中选择并校验 R2 三项直接读数。"""
        obs = self._r2_observer
        bridge = self._r2_bridge
        if obs is None or bridge is None:
            return None
        cached = getattr(frame, "_prepared_r2", None)
        if (
            isinstance(cached, dict)
            and cached.get("observer") is obs
            and cached.get("action_epoch") == self._action_epoch
        ):
            return cached
        prep = bridge.prepare_frame(
            frame,
            fetch_raw=self._raw_r2_fetch,
            declared_capabilities=self._provider_capabilities(),
            sleep_fn=time.sleep,
            fault_hook=self._apply_fault_hook,
            allow_retry=allow_retry,
        )
        from hiro_local_core.r2 import IDENTITY_STOP_REASONS

        if obs._selector.strict_identity_stop and prep.get("pre_reason") in IDENTITY_STOP_REASONS:
            from hiro.devices.gaku_autotools import SessionMismatchError

            raise SessionMismatchError(f"R2 身份或考试实例不匹配，强制停机：{prep['pre_reason']}")
        sample = prep["sample"]
        from hiro_local_core.r2 import R2_FIELDS, valid_r2_field

        raw = getattr(frame, "raw", None)
        if raw is None:
            raw = read_screen(frame.img, skip_fields=frozenset(R2_FIELDS) if prep["use_direct_only"] else frozenset())
        values = (
            sample.raw_values()
            if prep["use_direct_only"]
            else {
                "remaining_turns": raw.get("remaining_turns"),
                "hp": raw.get("hp"),
                "score": raw.get("my_score", raw.get("score")),
            }
        )
        ready = raw.get("hand_layout") not in OVERLAY_LAYOUTS and all(valid_r2_field(k, v) for k, v in values.items())
        prepared_sources = None
        override = None
        if ready and self.session is not None:
            from hiro.loop.sources import read_sources
            from hiro.vision.observe import observation

            t = getattr(frame, "wall_t", None) or time.time()
            candidate = observation(0, t, "HIF_EXAM", {**raw, **values, "my_score": values["score"]}, area="produce")
            prepared_sources = read_sources(
                "HIF_EXAM", t, self.session.state, candidate, 0, locked_fields=frozenset(R2_FIELDS)
            )
            for extra in prepared_sources[0]:
                if all(k in extra.fields for k in R2_FIELDS):
                    values = {k: extra.fields.pop(k) for k in R2_FIELDS}
                    override = extra.by
                    for k in R2_FIELDS:
                        extra.field_meta.pop(k, None)
        prepared = {
            "prepared_sources": prepared_sources,
            "override": override,
            "raw": raw,
            "sample_id": prep["point"].sample_id,
            "values": values,
            "remaining_turns": values["remaining_turns"] if ready else None,
            "action_epoch": self._action_epoch,
            "observer": obs,
            "decision_point": prep["decision_point"],
            "point": prep["point"],
            "sample": sample,
            "use_direct_only": prep["use_direct_only"],
            "pre_reason": prep["pre_reason"],
        }
        with contextlib.suppress(Exception):
            frame._prepared_r2 = prepared
        return prepared

    def read(self, frame: Any, memory: Any) -> tuple[Any | None, str]:
        obs = self._r2_observer
        bridge = self._r2_bridge
        has_stable_id = bool(getattr(frame, "sample_id", None) or getattr(frame, "frame_id", None))
        resolved = getattr(frame, "_resolved_r2", None)
        if (
            obs is not None
            and isinstance(resolved, dict)
            and resolved.get("observer") is obs
            and resolved.get("memory") is memory
            and resolved.get("action_epoch") == self._action_epoch
            and resolved.get("state") is not None
            and (resolved.get("was_explicit_prep") or has_stable_id)
        ):
            return resolved["state"], resolved["why"]

        direct_snap = None
        decision_point = self._r2_decision_point + 1
        sample_id: str | None = None
        was_explicit_prep = False
        prepared: dict[str, Any] | None = None
        res: Any = None

        if obs is not None and bridge is not None:
            self.last_r2_resolution = None
            cached_prep = getattr(frame, "_prepared_r2", None)
            was_explicit_prep = (
                isinstance(cached_prep, dict)
                and cached_prep.get("observer") is obs
                and cached_prep.get("action_epoch") == self._action_epoch
            )
            if was_explicit_prep:
                prepared = cached_prep
            else:
                bridge._frame_cache.pop(id(frame), None)
                prepared = self.prepare_frame(frame, allow_retry=False)
                # 未显式 prepare_frame 的复用帧（如离线测试循环）不在 read 后保留跨次缓存
                bridge._frame_cache.pop(id(frame), None)
                with contextlib.suppress(Exception):
                    delattr(frame, "_prepared_r2")
            if isinstance(prepared, dict) and prepared.get("observer") is obs:
                decision_point = prepared["decision_point"]
                direct_snap = prepared["sample"]
                sample_id = prepared["sample_id"]

        raw = prepared["raw"] if prepared is not None else getattr(frame, "raw", None)
        if raw is None:
            raw = read_screen(frame.img, skip_fields=frozenset())
        self.last_raw = raw
        if isinstance(raw, dict) and raw.get("hand_layout") in OVERLAY_LAYOUTS:
            return None, "hand_overlay"

        raw_for_observe: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
        lock_fields: frozenset[str] = frozenset()
        field_meta_overrides: dict[str, Any] | None = None

        if obs is not None and bridge is not None and prepared is not None:
            from hiro.devices.exam_direct import R2_FIELDS

            if prepared["remaining_turns"] is None:
                from hiro_local_core.r2 import valid_r2_field

                missing = [k for k, v in prepared["values"].items() if not valid_r2_field(k, v)]
                return None, f"r2_vision_incomplete:{','.join(missing)}"
            self._r2_decision_point = bridge._decision_point = decision_point
            choice = obs._selector.select(prepared["point"], direct_snap, lambda: prepared["values"])
            obs._sync_from_selector(choice)
            res = obs._to_resolution(choice)
            resolved_fields = res.values
            if prepared["override"]:
                from dataclasses import replace

                resolved_fields = prepared["values"]
                res = replace(res, values=resolved_fields, source="save")
            self.last_r2_resolution = res
            if self.r2_stats is not None and not choice.from_cache and res.source in ("direct", "vision"):
                self.r2_stats.record(res.source, res.fallback_reason)
                if self.session is not None and hasattr(self.session, "note"):
                    if res.source == "direct":
                        seq = direct_snap.snapshot_seq if direct_snap is not None else None
                        self.session.note(
                            f"H.I.F R2 数值来源=direct（seq={seq}，turns={res.values['remaining_turns']}、"
                            f"hp={res.values['hp']}、score={res.values['score']}）"
                        )
                    else:
                        self.session.note(
                            f"H.I.F R2 数值来源=vision（回退原因={res.fallback_reason or 'dual_compare'}，"
                            f"turns={res.values['remaining_turns']}、hp={res.values['hp']}、score={res.values['score']}）"
                        )
            if res.source == "stop":
                from hiro.devices.gaku_autotools import SessionMismatchError

                raise SessionMismatchError(f"R2 身份或考试实例不匹配，强制停机：{res.fallback_reason}")
            if res.source == "vision":
                missing = [k for k in R2_FIELDS if res.values.get(k) is None]
                if missing:
                    return None, f"r2_vision_incomplete:{','.join(missing)}"
            # 在调用 Session.observe / reduce 之前完成原子三项写入，确保记账、状态与出牌共用同一组读数
            raw_for_observe["remaining_turns"] = resolved_fields["remaining_turns"]
            raw_for_observe["hp"] = resolved_fields["hp"]
            raw_for_observe["my_score"] = resolved_fields["score"]
            raw_for_observe["score"] = resolved_fields["score"]
            with contextlib.suppress(Exception):
                frame.remaining = resolved_fields["remaining_turns"]
                frame.hp = resolved_fields["hp"]
                frame.score = resolved_fields["score"]
            lock_fields = frozenset(R2_FIELDS)
            from hiro.contracts import FieldMeta

            meta = FieldMeta(method=f"r2_{res.source}")
            field_meta_overrides = dict.fromkeys(R2_FIELDS, meta)

        fields_kw: dict[str, Any] = {
            "img": getattr(frame, "img", None),
            "lock_fields": lock_fields,
            "sample_id": sample_id,
        }
        if field_meta_overrides is not None and prepared is not None and res is not None:
            fields_kw["prepared_sources"] = prepared["prepared_sources"]
            fields_kw["field_meta_overrides"] = field_meta_overrides
            fields_kw["r2"] = {
                "source": "save" if prepared["override"] else f"r2_{res.source}",
                **({"by": prepared["override"]} if prepared["override"] else {}),
                "decision_point": decision_point,
                "sample_id": sample_id,
                "fallback_reason": res.fallback_reason,
                "state_seq": direct_snap.state_seq if direct_snap else None,
                "atomic_locked": True,
            }
        fields = screen_fields(raw_for_observe, self.session, **fields_kw)
        conflicts = self.session.state.conflicts if self.session is not None else None
        if lock_fields:
            state = screen_state(
                memory,
                self.profile,
                fields,
                frame,
                target_score=self.target_score,
                conflicts=conflicts,
                atomic_r2=True,
            )
        else:
            state = screen_state(
                memory,
                self.profile,
                fields,
                frame,
                target_score=self.target_score,
                conflicts=conflicts,
            )
        if obs is not None and (was_explicit_prep or has_stable_id):
            with contextlib.suppress(Exception):
                frame._resolved_r2 = {
                    "observer": obs,
                    "memory": memory,
                    "action_epoch": self._action_epoch,
                    "was_explicit_prep": was_explicit_prep,
                    "state": state,
                    "why": "screen",
                }
        return state, "screen"

    def confidence(self) -> str:
        return "screen"

    def executed(self, action, result) -> None:
        """出牌/喝饮料后通知 R2 直接读取器：下一次决策必须核验快照已跨过上一次动作。"""
        self._action_epoch += 1
        if self._r2_bridge is not None:
            self._r2_bridge.mark_action_sent()
            if self.session is not None and callable(getattr(self.session, "clear_sample_cache", None)):
                self.session.clear_sample_cache()
            self.last_r2_resolution = self.last_raw = None
        if self._r2_observer is not None:
            self._r2_observer.mark_action_sent()

    def previews(self, state: Any) -> list | None:
        return None

    def end(self, result: dict[str, Any] | None) -> None:
        if (
            self._r2_observer is not None
            and self.r2_stats is not None
            and (self.r2_stats.direct + self.r2_stats.vision) > 0
            and self.session is not None
            and hasattr(self.session, "note")
        ):
            self.session.note(self.r2_stats.summary_text())
        if self.session is not None and callable(getattr(self.session, "clear_sample_cache", None)):
            self.session.clear_sample_cache()
        self._r2_bridge = self._r2_observer = self._r2_provider = None
        self.last_raw = self.last_r2_resolution = None
