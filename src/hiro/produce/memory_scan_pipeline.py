"""回忆选择页的异步识别：主线程选格、翻详情页，后台线程做详情 OCR，异常格按槽位补读。"""

from __future__ import annotations

import contextlib
import logging
from concurrent.futures import Future

from hiro.produce import memory_picker as mp
from hiro.produce.scan_pipeline import ScanQueue

import numpy as np

logger = logging.getLogger(__name__)


class MemoryReads:
    def __init__(self, picker):
        self.picker = picker
        self.queue = ScanQueue()
        self.pending: dict[int, tuple[dict, dict, Future | None]] = {}
        page = getattr(picker, "_page", None)
        self._page: int | None = page if page in (1, 2) else None

    def capture(self, cell: dict, meta: dict) -> None:
        picker = self.picker
        self.pending[meta["slot"]] = (cell, meta, None)
        changed, first = picker.select_checked(cell)
        picker.ensure_open(img=first)
        if not changed and not (cell.get("rect") and first is not None and mp.cell_selected(first, cell)):
            return

        first_boxes = None
        if self._page not in (1, 2):
            # 跨分片或首次进选择页时，详情栏可能停在上一片留下的第 2 页：先用一次详情 OCR 校准，避免整片反相超时
            first_boxes = picker._detail_ocr(first)
            cur = mp.detail_page(first_boxes)
            self._page = cur if cur in (1, 2) else 1

        # 详情栏保持上次停在的页码：先按预期方向翻页，未变化时换另一方向重试一次，并按实际按下的方向更新页码
        first_btn, alt_btn = (mp.PAGE_NEXT, mp.PAGE_PREV) if self._page == 1 else (mp.PAGE_PREV, mp.PAGE_NEXT)
        picker.click(*first_btn)
        flipped, second = picker._wait_change(first, mp.DETAIL_ROI)
        used_btn = first_btn
        if not flipped:
            picker.ensure_open(img=second)
            cur2 = mp.detail_page(picker._detail_ocr(second))
            retry_btn = (mp.PAGE_NEXT if cur2 == 1 else mp.PAGE_PREV) if cur2 in (1, 2) else alt_btn
            picker.click(*retry_btn)
            flipped, second = picker._wait_change(first, mp.DETAIL_ROI)
            used_btn = retry_btn
        picker.ensure_open(img=second)
        if not flipped:
            return
        if callable(offer := getattr(picker, "offer_frame", None)):
            offer(second)  # 下一格「点之前」直接用这帧（同一屏、刚截的）
        self._page = 2 if used_btn == mp.PAGE_NEXT else 1
        with contextlib.suppress(AttributeError):
            picker._page = self._page
        self.pending[meta["slot"]] = (
            cell,
            {**meta, "refreshed": changed},
            self.queue.submit(self._read, first, second, first_boxes),
        )

    def _read(self, first, second, first_boxes=None) -> dict:
        picker = self.picker
        one = picker._detail_ocr(first) if first_boxes is None else first_boxes
        two = picker._detail_ocr(second)
        pages = {mp.detail_page(one): (first, one), mp.detail_page(two): (second, two)}
        if 1 not in pages or 2 not in pages:
            return {}
        img1, boxes1 = pages[1]
        _, boxes2 = pages[2]
        return {
            "stats": mp.stats_with_fallback(img1, boxes1, picker.ocr),
            **mp.read_card_page(boxes1),
            "abilities": mp.read_ability_page(boxes2),
        }

    @staticmethod
    def _problem(record: dict) -> str | None:
        if not record:
            return "detail_capture_incomplete"
        if not (record.get("card") or {}).get("card_id"):
            return "card_unread"
        return None

    def records(self, *, drain: bool = False) -> list[dict]:
        if drain:
            self.queue.close()
        out = []
        for _, meta, job in self.pending.values():
            if not drain and (job is None or not job.done()):
                continue
            if job is not None and job.cancelled():
                continue  # 选择页关了取消掉的：没读，不记（#469 review）
            try:
                read = job.result() if job is not None else {}
            except Exception as e:  # noqa: BLE001  一格识别出错不能拖垮整次扫描：当没读到，标可疑留给补读（#469 review）
                logger.warning("回忆扫描：第 %s 格识别出错，当没读到：%s", meta.get("slot"), e)
                read = {}
            problem = self._problem(read)
            out.append({**read, **meta, **({"suspect": problem} if problem else {})})
        return out

    def recall(self, entries: list[dict]) -> None:
        bad = {r["slot"]: i for i, r in enumerate(entries) if r.get("suspect")}
        if not bad:
            return
        if callable(ensure_open := getattr(self.picker, "ensure_open", None)):
            ensure_open()
        logger.info("回忆扫描：仅补读 %d 格", len(bad))
        for row, cells in mp.iter_rows(self.picker):
            for cell in cells:
                slot = row * 3 + cell["col"]
                if slot not in bad:
                    continue
                first, meta, _ = self.pending[slot]
                if float(np.abs(first["thumb"] - cell["thumb"]).mean()) > mp.CELL_MATCH_MAX:
                    continue
                changed, selected_img = self.picker.select_checked(cell)
                if not changed and not (
                    cell.get("rect") and selected_img is not None and mp.cell_selected(selected_img, cell)
                ):
                    continue
                read = self.picker.read_selected()
                if not self._problem(read):
                    entries[bad.pop(slot)] = {**read, **meta, "refreshed": changed}
            if not bad or row * 3 > max(bad):
                break
