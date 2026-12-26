"""在相同合成 HUD 上对比纯视觉与本机回环 Gaku R2 观测，核对每帧三项值和来源。"""

from __future__ import annotations

import json
import os
import statistics
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

from hiro.brain.state import ExamMemory
from hiro.defaults.exam_state import ScreenExamStateSource
from hiro.vision import assets, hif, ocr
from hiro_local.bridge.device_bridge import create_gaku_device

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SAMPLES = [(12, 44, 15200), (11, 30, 16800), (10, 25, 21000)]
WARMUP = 2
RUNS = 12


def frame(values):
    im = Image.new("RGB", (720, 1280), (25, 25, 25))
    draw = ImageDraw.Draw(im)
    draw.rectangle((223, 10, 345, 160), outline="white", width=2)
    draw.rectangle((230, 12, 315, 30), fill=(0, 125, 255))
    for box, n, size in zip((hif.BOX_TURNS, hif.BOX_HP, (229, 128, 346, 168)), values, (35, 28, 31)):
        x, y, r, b = box
        draw.text(
            ((x + r) // 2, (y + b) // 2),
            str(n),
            anchor="mm",
            font=ImageFont.truetype(str(assets.font_path()), size),
            fill="white",
        )
    return np.array(im)


def handler(root):
    class Replay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            payload = {
                "ok": True,
                "pid": 4242,
                "processStartTime": "1",
                "paths": {"gameRoot": root},
                "capabilities": ["r2_exam_direct"],
            }
            if self.path.startswith("/ui/snapshot?"):
                seq = self.server.seq
                turns, hp, score = SAMPLES[seq - 1]
                payload.update(
                    snapshotSeq=seq,
                    modalOpen=False,
                    examState={
                        "available": True,
                        "sourceKind": "runtime_model",
                        "examInstanceId": "offline",
                        "stateSeq": seq,
                        "remainingTurns": turns,
                        "hp": hp,
                        "score": score,
                        "stable": True,
                        "occluded": False,
                        "actionReflected": True,
                    },
                )
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Replay


def measure(server, device):
    images = [frame(values) for values in SAMPLES]
    samples = {"vision": [], "direct": []}
    for run in range(WARMUP + RUNS):
        for mode in ("vision", "direct") if run % 2 == 0 else ("direct", "vision"):
            hif.EXAM_CACHE.clear()
            src = ScreenExamStateSource()
            ctx = {"exam": "r2", "dual_compare": False}
            if mode == "direct":
                ctx["direct_provider"] = device
            src.begin(ctx)
            memory = ExamMemory(exam="r2")
            for seq, (img, expected) in enumerate(zip(images, SAMPLES), 1):
                server.seq = seq
                sample = SimpleNamespace(img=img, cards=[], drinks=[], remaining=None, hp=None, genki=None, raw=None)
                start = time.perf_counter_ns()
                state, why = src.read(sample, memory)
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if state is None:
                    raise RuntimeError(why)
                values = (state.remaining_turns, state.hp, state.score)
                origin = src.last_r2_resolution.source if src.last_r2_resolution else "vision"
                if origin != mode or values != expected or src.last_raw.get("error"):
                    raise RuntimeError((mode, origin, values, expected, src.last_raw.get("error")))
                if run >= WARMUP:
                    samples[mode].append(elapsed)
                src.executed("skip", None)
    medians = {key: statistics.median(values) for key, values in samples.items()}
    cold = {key: statistics.median(values[:: len(SAMPLES)]) for key, values in samples.items()}
    ratio = medians["direct"] / medians["vision"]
    print(
        json.dumps(
            {
                "ocr": ocr.engine(),
                "warmup_batches": WARMUP,
                "samples": SAMPLES,
                "median_ms": medians,
                "first_in_batch_ms": cold,
                "ratio": ratio,
                "timings_ms": samples,
            }
        )
    )
    return int(ratio > 1.10)


def main():
    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), handler(home)) as server:
        os.environ["HIRO_HOME"] = home
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            device = create_gaku_device(
                host="127.0.0.1",
                port=server.server_port,
                token="",
                install_dir=home,
                pending_dir=Path(home) / "pending",
            )
            device.connect()
            return measure(server, device)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
