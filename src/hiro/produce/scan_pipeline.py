"""只读扫描的异步识别队列：主线程负责设备操作与页面校验，后台单线程并发执行识别。"""

from __future__ import annotations

import os
from concurrent.futures import Future
from queue import Empty, Queue
from threading import Event, Thread

QUEUE_SIZE = 8


def enabled() -> bool:
    """缺省开（12-08 用户定）；HIRO_SCAN_PIPELINE=0 / off / false 关，排查扫描问题时退回同步识别。"""
    return os.getenv("HIRO_SCAN_PIPELINE", "1").strip().lower() not in ("0", "off", "false", "no")


class ScanQueue:
    """有界单工作线程队列：提交后立即开始识别，队满自动背压，异常退出时丢弃未开始的任务。"""

    def __init__(self, maxsize: int = QUEUE_SIZE):
        self.work: Queue = Queue(maxsize=maxsize)
        self._stop = Event()
        self.thread = Thread(target=self._run, name="read-only-scan-ocr", daemon=True)
        self._started = False

    def start(self) -> ScanQueue:
        if not self._started:
            self._started = True
            self.thread.start()
        return self

    def __enter__(self) -> ScanQueue:
        return self.start()

    def __exit__(self, exc_type, *_):
        self.close(cancel_pending=exc_type is not None)

    def submit(self, read, *args) -> Future:
        result: Future = Future()
        self.work.put((read, args, result))
        return result

    def _drain_pending(self) -> None:
        while True:
            try:
                item = self.work.get_nowait()
            except Empty:
                return
            if item is not None:
                item[2].cancel()

    def close(self, *, cancel_pending: bool = False) -> None:
        if not self._started:
            return
        if cancel_pending:
            self._stop.set()
            self._drain_pending()
        if self.thread.is_alive():
            self.work.put(None)
            self.thread.join()

    def _run(self) -> None:
        while True:
            item = self.work.get()
            if item is None:
                return
            read, args, result = item
            if self._stop.is_set():
                result.cancel()
                continue
            try:
                result.set_result(read(*args))
            except Exception as exc:  # noqa: BLE001
                result.set_exception(exc)
