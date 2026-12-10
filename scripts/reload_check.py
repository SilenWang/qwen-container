#!/usr/bin/env python3
"""空闲卸载 → 下一次请求 → 重新加载 的端到端自检。

    pixi run reload-check

只做**一次**完整往返，不重试：

  1. `/health` 可达、`/v1/status` 的 `loaded` 为 true（不是就先 `POST /load` 拉起来）
  2. `POST /unload?wait=N`，并等 `/v1/status` 真的变成 `loaded=false`
  3. 发**唯一一次** chat 补全（这一次请求必须自己把模型重新拉起来），计时
  4. 断言 HTTP 200、正文非空、`/v1/status` 回到 `loaded=true`

任何一步失败都 exit 1 并打印现场：HTTP 状态与响应体、`/v1/status`、`/v1/models`、容器状态、
healthcheck 历史与持久日志、最新 engine log 尾部、容器内 GPU 设备可访问性。**不要在脚本里加
"失败再试一次"**：那会把"第一次请求为什么加载失败"的现场抹掉。

环境变量：
  RELOAD_UNLOAD_WAIT_S     /unload?wait= 的秒数，默认 45（Strata 卸载自身最坏 20+5+20=45s）
  RELOAD_UNLOAD_TIMEOUT_S  控制请求的客户端超时，默认 90（必须大于上面的 45，否则客户端先放弃）
  RELOAD_LOAD_TIMEOUT_S    重载那次请求的超时，默认 900（Qwen4 512K 冷加载要 1–3 分钟）
  RELOAD_MODEL_WAIT_S      等 loaded 状态翻转的超时，默认 60
  RELOAD_MAX_TOKENS        重载请求的 max_tokens，默认 64
  RELOAD_PROMPT            重载请求的提示词
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import client as c  # noqa: E402

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROMPT = os.environ.get("RELOAD_PROMPT", "回答一个数字：17*23 等于多少？只写数字。")


def _env_number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        raise SystemExit(f"{name} 必须是数字，当前是 {raw!r}") from None


class ReloadFailed(RuntimeError):
    pass


def http(method: str, path: str, key: str, payload: dict | None = None,
         timeout: float = 30.0) -> tuple[int, object]:
    """一次请求，返回 (状态码, JSON 或原始文本)。HTTP 错误码也返回，不抛。"""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(c.base_url() + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        status = exc.code
    try:
        return status, json.loads(body) if body.strip() else {}
    except ValueError:
        return status, body


def status_snapshot(key: str) -> dict:
    code, body = http("GET", "/v1/status", key, timeout=10)
    return body if isinstance(body, dict) else {"http": code, "body": body}


def loaded_now(key: str) -> bool | None:
    value = status_snapshot(key).get("loaded")
    return value if isinstance(value, bool) else None


def wait_loaded(key: str, want: bool, timeout: float, what: str) -> float:
    started = time.time()
    while time.time() - started < timeout:
        if loaded_now(key) is want:
            return time.time() - started
        time.sleep(1.0)
    raise ReloadFailed(f"{timeout:.0f}s 内模型没有进入 loaded={str(want).lower()}（{what}）")


def _run(cmd: list[str], timeout: float = 60) -> str:
    """只读诊断命令；没有 docker 时返回一行说明，不抛。"""
    try:
        out = subprocess.run(cmd, cwd=PROJECT_DIR, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"（跳过：{type(exc).__name__}: {exc}）"
    text = ((out.stdout or "") + (out.stderr or "")).strip()
    return text or f"（无输出，exit {out.returncode}）"


def dump_evidence(key: str) -> None:
    """失败现场：只读。每条命令都是 best-effort，一条不可用不影响其它输出。"""
    print("\n===== 失败现场（只读）=====")
    print("[GET /v1/status]")
    print(json.dumps(status_snapshot(key), ensure_ascii=False, indent=1)[:2000])
    code, models = http("GET", "/v1/models", key, timeout=10)
    print(f"\n[GET /v1/models] HTTP {code}")
    print((models if isinstance(models, str) else json.dumps(models, ensure_ascii=False))[:1500])
    print("\n[容器状态]")
    print(_run(["docker", "compose", "ps"]))
    print("\n[health 历史（Docker 只留最近 5 条）]")
    print(_run(["docker", "inspect", "qwen-strata", "--format", "{{json .State.Health}}"])[:3000])
    print("\n[持久化的 health 探测日志（/data/state/health.log 尾部）]")
    print(_run(["docker", "compose", "exec", "-T", "strata", "sh", "-lc",
                "tail -n 20 /data/state/health.log 2>/dev/null || echo '（没有 health.log）'"]))
    print("\n[服务端日志：卸载 / 重载 / 重试标记]")
    print(_run(["docker", "compose", "exec", "-T", "strata", "sh", "-lc",
                "f=$(ls -t /data/state/strata/runtime/*.server.log 2>/dev/null | head -1); "
                "if [ -n \"$f\" ]; then echo \"== $f\"; "
                "grep -nE 'model unloaded|loading the model again|the engine is running again|"
                "the engine did not start|did not report READY|exited before it was ready|"
                "engine process ended|model not found' \"$f\" | tail -20; "
                "else echo '（没有 server.log：不是 compose 起的？）'; fi"]))
    print("\n[最新 engine log：启动时间戳 + 尾部]")
    print(_run(["docker", "compose", "exec", "-T", "strata", "sh", "-lc",
                "f=$(ls -t /data/state/strata/launch/*.engine.log 2>/dev/null | head -1); "
                "if [ -n \"$f\" ]; then echo \"== $f\"; grep -n 'engine started' \"$f\" | tail -5; "
                "echo '-- 尾部 --'; tail -n 60 \"$f\"; else echo '（没有 engine log）'; fi"]))
    print("\n[容器内 GPU 设备可访问性]")
    print(_run(["docker", "compose", "exec", "-T", "strata",
                "/opt/strata/terminal/python/bin/python3", "/opt/qwen/healthcheck.py"]))
    print("\n[容器内 nvidia-smi]")
    print(_run(["docker", "compose", "exec", "-T", "strata", "nvidia-smi"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="空闲卸载后第一次请求能否重新加载模型")
    parser.add_argument("--url", default="", help="覆盖服务地址，如 http://127.0.0.1:8080")
    args = parser.parse_args(argv)
    if args.url:
        parts = urllib.parse.urlsplit(args.url if "://" in args.url else "http://" + args.url)
        os.environ["STRATA_BIND_ADDR"] = parts.hostname or "127.0.0.1"
        os.environ["STRATA_PORT"] = str(parts.port or 8080)
    c.load_env()

    unload_wait = _env_number("RELOAD_UNLOAD_WAIT_S", 45.0)
    unload_timeout = _env_number("RELOAD_UNLOAD_TIMEOUT_S", 90.0)
    load_timeout = _env_number("RELOAD_LOAD_TIMEOUT_S", 900.0)
    model_wait = _env_number("RELOAD_MODEL_WAIT_S", 60.0)
    max_tokens = int(_env_number("RELOAD_MAX_TOKENS", 64))
    if unload_timeout <= unload_wait:
        raise SystemExit(f"RELOAD_UNLOAD_TIMEOUT_S（{unload_timeout:.0f}）必须大于 "
                         f"RELOAD_UNLOAD_WAIT_S（{unload_wait:.0f}），否则客户端会在服务端卸载完成前先放弃")

    print(f"服务：{c.base_url()}  （卸载后第一次请求的超时 {load_timeout:.0f}s）")
    key = c.api_key()
    if not key:
        print("!! 没有 API key：设 STRATA_API_KEY，或先 `pixi run up` 让容器生成 /data/state/api-key",
              file=sys.stderr)
        return 1

    print("[1/5] 等 API 就绪")
    try:
        waited = c.wait_ready(timeout=60)
        print(f"      /health 就绪，用时 {waited:.1f}s")
    except SystemExit as exc:
        print(f"!! {exc}", file=sys.stderr)
        dump_evidence(key)
        return 1

    print("[2/5] 确认起始状态是 loaded=true（不是就先 POST /load）")
    try:
        if loaded_now(key) is not True:
            print("      当前未加载，POST /load 预热……")
            code, body = http("POST", "/load", key, payload={}, timeout=unload_timeout)
            if code != 200:
                raise ReloadFailed(f"POST /load 返回 HTTP {code}：{body}")
            took = wait_loaded(key, True, load_timeout, "POST /load 预热")
            print(f"      预热完成，用时 {took:.1f}s")
        else:
            print("      已经是 loaded=true")
    except ReloadFailed as exc:
        print(f"!! 预热失败：{exc}", file=sys.stderr)
        dump_evidence(key)
        return 1

    model_id = "strata"
    code, models = http("GET", "/v1/models", key, timeout=10)
    if code == 200 and isinstance(models, dict):
        data = models.get("data") or []
        if data and isinstance(data[0], dict) and data[0].get("id"):
            model_id = str(data[0]["id"])
    print(f"      模型名：{model_id}")

    print(f"[3/5] POST /unload?wait={unload_wait:.0f}（客户端超时 {unload_timeout:.0f}s）")
    try:
        code, body = http("POST", f"/unload?wait={unload_wait:.0f}", key, payload={},
                          timeout=unload_timeout)
        print(f"      HTTP {code} {body}")
        if code == 409:
            raise ReloadFailed("还有请求在跑（409）；等空闲后再跑一次 reload-check")
        if code != 200:
            raise ReloadFailed(f"卸载失败：HTTP {code} {body}")
        took = wait_loaded(key, False, model_wait, "等 /unload 生效")
        print(f"      已确认 loaded=false，用时 {took:.1f}s")
    except ReloadFailed as exc:
        print(f"!! 卸载阶段失败：{exc}", file=sys.stderr)
        dump_evidence(key)
        return 1

    print("[4/5] 发送卸载后的第一次请求（只发一次，不重试）")
    started = time.time()
    try:
        code, resp = http("POST", "/v1/chat/completions", key, payload={
            "model": model_id,
            "messages": [{"role": "user", "content": PROMPT}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }, timeout=load_timeout)
        load_seconds = time.time() - started
        if code != 200:
            text = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False)
            raise ReloadFailed(f"HTTP {code}：{text[:800]}")
    except ReloadFailed as exc:
        print(f"!! 卸载后的第一次请求失败（{load_seconds:.1f}s）：{exc}", file=sys.stderr)
        dump_evidence(key)
        return 1
    except Exception as exc:  # noqa: BLE001 - 超时 / 断连同样是失败，把原文带出去
        print(f"!! 卸载后的第一次请求失败（{time.time() - started:.1f}s）：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        dump_evidence(key)
        return 1

    data = resp if isinstance(resp, dict) else {}
    content = c.completion_text(data)
    usage = data.get("usage") or {}
    print(f"      HTTP 200，端到端 {load_seconds:.1f}s，生成 {usage.get('completion_tokens', '?')} tok")
    print(f"      内容：{content[:120]!r}")
    if not content:
        print("!! 返回正文为空（思考段可能吃光 max_tokens）：调大 RELOAD_MAX_TOKENS 再跑",
              file=sys.stderr)
        dump_evidence(key)
        return 1

    print("[5/5] 确认重载后 loaded=true")
    try:
        took = wait_loaded(key, True, model_wait, "重载后状态")
    except ReloadFailed as exc:
        print(f"!! 请求成功了但状态没有回到 loaded=true：{exc}", file=sys.stderr)
        dump_evidence(key)
        return 1
    print(f"      loaded=true（{took:.1f}s 内确认）")

    print("\n===== reload-check 通过：卸载 → 下一次请求 → 重新加载 正常 =====")
    print(f"冷加载到首个回答：{load_seconds:.1f}s；接口 {c.base_url()}/v1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
