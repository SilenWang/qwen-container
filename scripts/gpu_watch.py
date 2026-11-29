#!/usr/bin/env python3
"""GPU 可访问性探针：每分钟记录带时间戳的探测，保留首次失权与恢复时间。

背景（SIL-1041）：`qwen-strata` 长跑约一天后会失去 NVIDIA 设备 cgroup 访问——
`open('/dev/nvidiactl')` 返回 `EPERM`、`nvidia-smi` 报 `Failed to initialize NVML:
Unknown Error`；此时 API 还活着、模型处于已卸载状态，下一次请求要重载时引擎
`exit code 1`，Strata 返回 503。`docker restart` 后恢复。

本探针**只读**：开设备节点、请求 `/health`，不建 CUDA 上下文、不触发推理、不重启
任何容器。检测到失权只告警（限次），不做自动重启——`docker restart` 需要 docker
socket，而且会覆盖 `/data/state/strata/launch/*.engine.log`（下一次 launch 会截断），
先把现场留下。恢复命令见 `pixi run gpu-recover`。

环境变量：
  STRATA_URL                   服务地址，默认 http://strata:8080
  STRATA_KEY_FILE              API key，默认 /data/state/api-key
  STRATA_GPU_WATCH_INTERVAL_S  探测间隔，默认 60
  STRATA_GPU_WATCH_LOG         追加日志，默认 /data/state/gpu-watch.log（不可写退回 /tmp/gpu-watch.log）
  STRATA_GPU_SNAPSHOT_DIR      FIRST-FAIL 快照目录，默认 /data/state
  STRATA_GPU_DEVICES           逗号分隔的设备，默认 /dev/nvidiactl,/dev/nvidia0,/dev/nvidia-uvm
"""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:                                            # 容器里两个脚本挂在同一目录
    from healthcheck import api_state, gpu_state
except ImportError:                             # 单独拷走 gpu_watch.py 时也不至于起不来
    import urllib.error
    import urllib.request

    def gpu_state(device: str) -> str:          # noqa: D103 - 与 healthcheck.gpu_state 相同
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

    def api_state(base_url: str, key_file: str = "/data/state/api-key",
                  timeout: float = 2.0) -> tuple[str, bool | None]:
        try:
            with urllib.request.urlopen(base_url.rstrip("/") + "/health", timeout=timeout) as resp:
                if resp.status != 200:
                    return "down", None
            return "ok", None
        except (OSError, urllib.error.URLError):
            return "down", None


DEFAULT_URL = "http://strata:8080"
DEFAULT_KEY_FILE = "/data/state/api-key"
DEFAULT_LOG = "/data/state/gpu-watch.log"
FALLBACK_LOG = "/tmp/gpu-watch.log"
DEFAULT_DEVICES = "/dev/nvidiactl,/dev/nvidia0,/dev/nvidia-uvm"
DEFAULT_INTERVAL_S = 60.0
ALERT_AFTER = 3                 # 连续失败几次才告警
ALERT_EVERY_S = 1800.0          # 告警间隔
MAX_ALERTS = 3                  # 一段故障最多告警几次，避免刷屏
HINT = "先保存现场（引擎日志/服务日志/dmesg），再 pixi run gpu-recover（docker compose restart strata）"


class WatchState:
    def __init__(self) -> None:
        self.first_fail_at: float | None = None          # 任一类失败（api 或设备）的起点
        self.device_first_fail_at: float | None = None   # 第一次设备失权（快照只认这个）
        self.fail_streak = 0
        self.alerts = 0
        self.last_alert_at = 0.0


def timestamp(now: float) -> str:
    return _dt.datetime.fromtimestamp(now, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def probe_gpu(devices: list[str]) -> tuple[bool, str]:
    for dev in devices:
        state = gpu_state(dev)
        if state != "ok":
            return False, f"{state}({dev})"
    return True, "ok"


def tick(state: WatchState, gpu_ok: bool, gpu_detail: str, api: str, loaded: bool | None,
         now: float, alert_after: int = ALERT_AFTER, alert_every_s: float = ALERT_EVERY_S,
         max_alerts: int = MAX_ALERTS) -> list[str]:
    """一次探测 → 事件行列表（带时间戳）。纯函数，便于测试。"""
    ts = timestamp(now)
    loaded_text = "unknown" if loaded is None else str(loaded).lower()
    healthy = gpu_ok and api == "ok"
    if healthy:
        lines = [f"{ts} gpu=ok api=ok loaded={loaded_text}"]
        if state.first_fail_at is not None or state.device_first_fail_at is not None:
            since = state.first_fail_at if state.first_fail_at is not None else state.device_first_fail_at
            down_for = int(now - since)
            lines.insert(0, f"{ts} event=RECOVERED down_for_s={down_for} "
                            f"first_fail_at={timestamp(since)}")
            state.first_fail_at = None
            state.device_first_fail_at = None
            state.fail_streak = 0
            state.alerts = 0
            state.last_alert_at = 0.0
        return lines

    state.fail_streak += 1
    lines = [f"{ts} gpu={gpu_detail} api={api} loaded={loaded_text}"]
    if state.first_fail_at is None:
        state.first_fail_at = now
        state.last_alert_at = 0.0
        lines.append(f"{ts} event=FIRST-FAIL gpu={gpu_detail} api={api} loaded={loaded_text} hint={HINT}")

    # 设备快照只认「第一次设备失权」：API 抖动不能占掉唯一的快照槽位。
    if not gpu_ok and state.device_first_fail_at is None:
        state.device_first_fail_at = now
        lines.append(f"{ts} event=DEVICE-FIRST-FAIL gpu={gpu_detail} api={api} loaded={loaded_text} hint={HINT}")

    due = state.last_alert_at == 0.0 or now - state.last_alert_at >= alert_every_s
    if state.fail_streak >= alert_after and due and state.alerts < max_alerts:
        state.alerts += 1
        state.last_alert_at = now
        lines.append(f"{ts} event=ALERT n={state.alerts}/{max_alerts} streak={state.fail_streak} "
                     f"gpu={gpu_detail} api={api} loaded={loaded_text} hint={HINT}")
    return lines


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError as exc:
        return f"SKIP: {path}: {exc.strerror}"


def first_fail_snapshot(devices: list[str], now: float, out_dir: str,
                        bpftool: str | None = None) -> tuple[str, str]:
    """第一次设备失权时写本容器侧快照，返回 (内容, 写入路径；写不进去为空)。

    只读：`/proc/self/cgroup`、设备 inode / rdev / open errno、bpftool 是否存在。
    主容器的 PID/cgroup 在另一个 namespace，本容器拿不到——这一条会明确写进 gaps，
    不在采集上开 privileged / docker socket。
    """
    ts = timestamp(now)
    tool = bpftool if bpftool is not None else shutil.which("bpftool")
    lines = [
        f"time={ts}",
        "source=gpu-watch（本容器；主容器在另一个 PID namespace，完整现场用宿主侧 pixi run gpu-snapshot）",
        "== /proc/self/cgroup ==",
        _read_text("/proc/self/cgroup"),
        "== devices ==",
    ]
    for dev in devices:
        try:
            st = os.stat(dev)
        except OSError as exc:
            lines.append(f"{dev} stat_failed errno={exc.errno}({exc.strerror})")
            continue
        try:
            fd = os.open(dev, os.O_RDONLY)
        except OSError as exc:
            opened = f"open=errno={exc.errno}({exc.strerror})"
        else:
            os.close(fd)
            opened = "open=ok"
        lines.append(f"{dev} inode={st.st_ino} rdev={os.major(st.st_rdev)}:{os.minor(st.st_rdev)} "
                     f"mode={oct(st.st_mode & 0o7777)} {opened}")
    lines.append("== bpftool ==")
    lines.append(f"bpftool={tool}" if tool else "SKIP: bpftool not found in this container")
    lines.append("== gaps（明确记录，不用 privileged / docker socket 补） ==")
    lines.append("SKIP: qwen-strata /proc/<pid>/cgroup — 本容器与主容器 PID namespace 不同")
    lines.append("SKIP: DeviceRequests / docker cgroup 路径 — 本容器没有 docker socket（设计如此）")
    lines.append("TODO: 宿主机上运行 `pixi run gpu-snapshot` 抓主容器 cgroup / eBPF / DeviceRequests")
    text = "\n".join(lines) + "\n"
    name = f"gpu-watch-device-first-fail-{ts.replace(':', '')}.txt"
    path = os.path.join(out_dir, name)
    try:
        os.makedirs(out_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        return text, ""
    return text, path


def probe_once(state: WatchState, devices: list[str], url: str, key_file: str,
               snapshot_dir: str, now: float | None = None) -> list[str]:
    """一次探测 + 第一次设备失权快照。返回要写日志的行。"""
    now = time.time() if now is None else now
    gpu_ok, detail = probe_gpu(devices)
    api, loaded = api_state(url, key_file)
    lines = tick(state, gpu_ok, detail, api, loaded, now)
    if any("event=DEVICE-FIRST-FAIL" in line for line in lines):
        _text, saved = first_fail_snapshot(devices, now, snapshot_dir)
        lines.append(f"{timestamp(now)} snapshot={saved or 'SKIP: snapshot dir unwritable'}")
    return lines


def append_log(path: str | None, lines: list[str], fallback: str = FALLBACK_LOG) -> None:
    """追加到 path；写不进去（数据目录只读等）就退回 fallback；都失败时只剩 stdout。"""
    tried: set[str] = set()
    for target in (path, fallback):
        if not target or target in tried:
            continue
        tried.add(target)
        try:
            with open(target, "a", encoding="utf-8") as fh:
                for line in lines:
                    fh.write(line + "\n")
            return
        except OSError:
            continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GPU 可访问性探针（只读）")
    parser.add_argument("--once", action="store_true", help="只探测一次就退出")
    args = parser.parse_args(argv)

    url = os.environ.get("STRATA_URL", DEFAULT_URL).rstrip("/")
    key_file = os.environ.get("STRATA_KEY_FILE", DEFAULT_KEY_FILE)
    log_path = os.environ.get("STRATA_GPU_WATCH_LOG", DEFAULT_LOG)
    interval = max(10.0, float(os.environ.get("STRATA_GPU_WATCH_INTERVAL_S", DEFAULT_INTERVAL_S)))
    devices = [d.strip() for d in os.environ.get("STRATA_GPU_DEVICES", DEFAULT_DEVICES).split(",") if d.strip()]
    snapshot_dir = os.environ.get("STRATA_GPU_SNAPSHOT_DIR", "/data/state")
    if not log_path:
        log_path = "/tmp/gpu-watch.log"

    state = WatchState()

    def once() -> None:
        lines = probe_once(state, devices, url, key_file, snapshot_dir)
        for line in lines:
            print(line, flush=True)
        append_log(log_path, lines)

    if args.once:
        once()
        return 0

    print(f"[gpu-watch] 每 {interval:.0f}s 探测一次：devices={','.join(devices)} api={url} log={log_path}",
          flush=True)
    while True:
        try:
            once()
        except Exception as exc:                     # noqa: BLE001 - 探测线程不能因一次异常退出
            print(f"{timestamp(time.time())} event=PROBE-ERROR {exc}", flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
