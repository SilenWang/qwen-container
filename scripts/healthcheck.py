#!/usr/bin/env python3
"""容器健康检查：区分「API 正常但模型已卸载」和「GPU 设备不可用」。

镜像自带的 healthcheck 用 `/v1/models` 是否非空当健康；空闲卸载后模型列表变成
`unloaded`，`start_period` 一过就必然 `unhealthy` —— 这会把「正常卸载」误判成故障，
掩盖真正的问题（SIL-1041：长跑后失去 NVIDIA 设备 cgroup 访问）。

这里的判定：

- API `/health` 可达（200）且 GPU 设备能打开 → **healthy**；`loaded=true/false` 都算健康，
  因为卸载后下一次请求会自动加载；
- API 可达但 GPU 打不开（`EPERM` / 设备缺失）→ **unhealthy**，输出里写清 `gpu=eperm(...)`；
- API 不可达 → **unhealthy**（服务本身）。

`/health` 返回 200 但 body 里没有 `loaded`（或旧镜像根本没有 `/health`）时，用 `/v1/status`
（带 `/data/state/api-key`）兜底取 `loaded`；两者都不通才算 `api=down`。

输出一行 `api=... gpu=... loaded=...`，Docker 会记进 `docker inspect .State.Health.Log`。

只用标准库；容器里由 compose 的健康检查调用。
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8080"
DEFAULT_GPU_DEVICE = "/dev/nvidiactl"
DEFAULT_KEY_FILE = "/data/state/api-key"


def _get(url: str, key: str = "", timeout: float = 2.0) -> tuple[int, bytes]:
    req = urllib.request.Request(url)
    if key:
        req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def _api_key(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def gpu_state(device: str = DEFAULT_GPU_DEVICE) -> str:
    """`ok` / `eperm` / `missing` / `error:<errno>`；只打开设备，不建 CUDA 上下文。"""
    try:
        fd = os.open(device, os.O_RDONLY)
    except PermissionError:
        return "eperm"
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        return f"error:{exc.errno}"
    else:
        os.close(fd)
        return "ok"


def api_state(base_url: str, key_file: str = DEFAULT_KEY_FILE, timeout: float = 2.0) -> tuple[str, bool | None]:
    """返回 (`ok`/`down`, loaded)。

    `/health` 免鉴权且带 `loaded` 时直接用；否则（body 没有 `loaded`、旧镜像 404、或不可达）
    用 `/v1/status`（带 key）兜底。只有两者都不通才是 `down`。
    """
    base = base_url.rstrip("/")
    health_ok = False
    loaded: bool | None = None
    try:
        status, body = _get(base + "/health", timeout=timeout)
        if status == 200:
            health_ok = True
            try:
                payload = json.loads(body or b"{}")
                if "loaded" in payload:
                    loaded = bool(payload["loaded"])
            except ValueError:
                pass
    except (OSError, urllib.error.URLError):
        pass
    if loaded is not None:
        return "ok", loaded

    key = _api_key(key_file)
    try:
        _, raw = _get(base + "/v1/status", key=key, timeout=timeout)
        payload = json.loads(raw or b"{}")
        return "ok", (bool(payload["loaded"]) if "loaded" in payload else None)
    except (OSError, ValueError, urllib.error.URLError, KeyError):
        return ("ok" if health_ok else "down"), None


def evaluate(api: str, gpu: str, loaded: bool | None) -> tuple[int, str]:
    """(exit code, 一行说明)。模型卸载不是故障；GPU 打不开才是。"""
    loaded_text = "unknown" if loaded is None else str(loaded).lower()
    line = f"api={api} gpu={gpu} loaded={loaded_text}"
    if api != "ok":
        return 1, line + " (API unreachable)"
    if gpu != "ok":
        return 1, line + " (GPU device unavailable: relaunch is impossible until the container restarts)"
    return 0, line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Strata 容器健康检查")
    parser.add_argument("--url", default=os.environ.get("STRATA_URL", DEFAULT_URL))
    parser.add_argument("--gpu-device", default=os.environ.get("STRATA_GPU_DEVICE", DEFAULT_GPU_DEVICE))
    parser.add_argument("--key-file", default=os.environ.get("STRATA_KEY_FILE", DEFAULT_KEY_FILE))
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args(argv)

    api, loaded = api_state(args.url, args.key_file, args.timeout)
    gpu = gpu_state(args.gpu_device)
    code, line = evaluate(api, gpu, loaded)
    print(line, flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
