"""后台服务托管的常驻 UINet 推理进程。"""

from __future__ import annotations

import logging
import multiprocessing
import os
import threading
from collections.abc import Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

from hiro.bench_bridge import algo_spec, preflight
from hiro.cli import client, play_prefs

logger = logging.getLogger(__name__)
_algo = None


def _warm() -> dict | None:
    global _algo
    from hiro.bench_bridge.advisor import load_algo

    _algo = load_algo(download=False)
    return preflight.runtime_key()


def _decide(obs: dict) -> dict:
    assert _algo is not None
    result = _algo.decide(SimpleNamespace(obs=obs))
    return {"action": result.action, "meta": result.meta}


class ResidentUINet:
    def __init__(self, home: Path):
        self.home = home
        self.lock = threading.Lock()
        self.pool: ProcessPoolExecutor | None = None
        self.loading: Future | None = None
        self.generation = 0

    def _stop(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
        self.pool = self.loading = None

    def close(self) -> None:
        with self.lock:
            self._stop()

    def sync(self) -> None:
        with self.lock:
            if not play_prefs.uinet_settings(self.home)[1] or not preflight.builtin_uinet():
                self._stop()
                return
            if self.loading is not None:
                if not self.loading.done():
                    return
                try:
                    key = self.loading.result()
                except Exception:  # noqa: BLE001
                    key = None
                if key is not None and key == preflight.runtime_key():
                    return
                self._stop()
            self.pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
            self.loading = self.pool.submit(_warm)
            self.generation += 1

    def ready(self, *, wait: bool) -> dict:
        if wait:
            self.sync()
        with self.lock:
            future, generation = self.loading, self.generation
        if future is None or (not wait and not future.done()):
            return {}
        try:
            key = future.result(timeout=60)
        except Exception:  # noqa: BLE001
            return {}
        with self.lock:
            if future == self.loading and key is not None and key == preflight.runtime_key():
                return {"generation": generation, "spec": key["spec"]}
        return {}

    def decide(self, generation: int, obs: dict) -> dict:
        with self.lock:
            if self.pool is None or generation != self.generation:
                return {}
            try:
                call = self.pool.submit(_decide, obs)
            except BrokenProcessPool:
                self._stop()
                return {}
        try:
            return call.result(timeout=30)
        except (BrokenProcessPool, FutureTimeout):
            return {}
        except Exception as exc:  # noqa: BLE001
            return {"error": f"{type(exc).__name__}: {exc}"}


_local: ContextVar[ResidentUINet | None] = ContextVar("local_uinet", default=None)


@contextmanager
def use_local(uinet: ResidentUINet) -> Iterator[None]:
    token = _local.set(uinet)
    try:
        yield
    finally:
        _local.reset(token)


def ready(*, wait: bool = False) -> int | None:
    if not preflight.builtin_uinet() or os.environ.get("GKMS_UINET_MODEL"):
        return None
    local = _local.get()
    status = (
        local.ready(wait=wait)
        if local is not None
        else client.post_if_running("exam/uinet/ready", {"wait": wait}, timeout=65 if wait else 0.15)
    )
    return status.get("generation") if status.get("spec") == algo_spec() else None


class RemoteUINet:
    name = "uinet"
    needs_gkms = True

    def __init__(self, generation: int):
        self.generation = generation
        self.local = None

    def begin(self, ctx) -> None:
        pass

    def decide(self, ctx):
        if self.local is None:
            result = client.post_if_running(
                "exam/uinet/decide",
                {"generation": self.generation, "obs": ctx.obs},
                timeout=32,
            )
            if "error" in result:
                raise RuntimeError(result["error"])
            if result:
                from gkbench.algos.base import Decision  # type: ignore[import-not-found]

                return Decision(tuple(result["action"]), result["meta"])
            from hiro import outcome
            from hiro.bench_bridge.advisor import load_algo

            logger.info("常驻 UINet 已不可用，回退到当前任务加载")
            outcome.degraded("常驻 UINet", "已不可用", fallback="当前任务加载")
            self.local = load_algo()
        return self.local.decide(ctx)


def connect() -> RemoteUINet | None:
    if os.environ.get("HIRO_UINET_RESIDENT") == "1" and (generation := ready(wait=True)) is not None:
        return RemoteUINet(generation)
    return None
