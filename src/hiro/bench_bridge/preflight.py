"""UINet 开局预检缓存。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from hiro.bench_bridge import DEFAULT_ALGO, UINET_COMMIT, UINET_TABLES, algo_spec, cache_dir
from hiro.state import master_dir


def builtin_uinet() -> bool:
    spec = algo_spec()
    return (
        spec.partition(":")[0] == DEFAULT_ALGO
        and "master=" not in spec
        and "model=" not in spec
        and not os.environ.get("GKBENCH_UINET_MASTER")
        and not os.environ.get("GAKUMAS_MASTER_COMMIT")
    )


def _active_model(cache: Path) -> list | None:
    if env := os.environ.get("GKMS_UINET_MODEL"):
        candidates = (Path(env).expanduser(),)
    else:
        name = f"gkms_uinet-{UINET_COMMIT[:12]}"
        candidates = (cache / f"{name}.onnx", cache / f"{name}-opset18.onnx")
    for path in candidates:
        try:
            st = path.stat()
        except OSError:
            continue
        return [str(path), st.st_size, st.st_mtime_ns]
    return None


def runtime_key() -> dict | None:
    if not builtin_uinet():
        return None
    master = master_dir.locate().dir
    pointer = master_dir.read_pointer(master)
    if pointer is None or not isinstance(commit := pointer.get("commit"), str):
        return None
    cache = cache_dir()
    exported = cache / f"uinet-master-{commit[:12]}"
    if not all((exported / f"{table}.jsonl").is_file() for table in UINET_TABLES):
        return None
    model = _active_model(cache)
    if model is None:
        return None
    return {
        "spec": algo_spec(),
        "python": sys.executable,
        "master": commit,
        "model": model,
    }


def is_ready(path: Path) -> bool:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        key = runtime_key()
        return key is not None and saved == key
    except (OSError, ValueError):
        return False


def remember_success(path: Path) -> None:
    try:
        key = runtime_key()
        if key is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(key, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
