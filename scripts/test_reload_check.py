#!/usr/bin/env python3
"""scripts/reload_check.py 的单元测试：本机回环上的假 Strata 服务，不需要 GPU / docker。

覆盖：
- 正常往返（卸载 → 下一次请求重新加载）→ exit 0，并打印冷加载耗时；
- 卸载后第一次请求 503 → exit 1，响应体原样出现在输出里（不重试、不吞掉现场）；
- 卸载请求带 ?wait=，且客户端超时大于 wait；
- 与宿主 docker 解耦：`STRATA_NO_DOCKER_KEY=1` 时 `client.api_key()` 不再回退
  `docker compose exec`，所以在**有 docker、qwen-strata 正在跑**的机器上也不会读到真实 key。

    pixi run test
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "reload_check.py")


class State:
    loaded = True
    unload_calls: list[str] = []
    load_calls = 0
    chat_calls = 0
    chat_failure: tuple[int, dict] | None = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # noqa: D401 - quiet test server
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = urlsplit(self.path).path
        if path == "/health":
            self._send(200, {"status": "ok", "loaded": State.loaded})
        elif path == "/v1/status":
            self._send(200, {"loaded": State.loaded, "activity": {"in_flight": 0}})
        elif path == "/v1/models":
            self._send(200, {"object": "list", "data": [
                {"id": "strata", "status": {"value": "loaded" if State.loaded else "unloaded"}}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._read_body()
        path = urlsplit(self.path).path
        if path == "/unload":
            State.unload_calls.append(self.path)
            State.loaded = False
            self._send(200, {"status": "unloaded"})
        elif path == "/load":
            State.load_calls += 1
            State.loaded = True
            self._send(200, {"status": "loaded"})
        elif path == "/v1/chat/completions":
            State.chat_calls += 1
            if State.chat_failure is not None:
                code, payload = State.chat_failure
                self._send(code, payload)
                return
            State.loaded = True                      # 第一次请求把模型拉起来
            self._send(200, {
                "choices": [{"message": {"role": "assistant", "content": "391"}}],
                "usage": {"completion_tokens": 1, "prompt_tokens": 12},
            })
        else:
            self._send(404, {"error": "not found"})


class ReloadCheckTest(unittest.TestCase):
    def setUp(self) -> None:
        State.loaded = True
        State.unload_calls = []
        State.load_calls = 0
        State.chat_calls = 0
        State.chat_failure = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def run_check(self, **env: str) -> subprocess.CompletedProcess[str]:
        merged = os.environ.copy()
        merged.update({
            "STRATA_API_KEY": "test-key",
            # 这台机器可能真的有 docker 和跑着的 qwen-strata：单测不能靠 docker 回退拿 key
            "STRATA_NO_DOCKER_KEY": "1",
            "RELOAD_UNLOAD_WAIT_S": "5",
            "RELOAD_UNLOAD_TIMEOUT_S": "10",
            "RELOAD_MODEL_WAIT_S": "5",
            "RELOAD_LOAD_TIMEOUT_S": "10",
            "RELOAD_MAX_TOKENS": "16",
        })
        merged.update(env)
        return subprocess.run(
            [sys.executable, SCRIPT, "--url", self.url],
            env=merged, capture_output=True, text=True, timeout=120,
        )

    def test_unload_then_next_request_reloads(self) -> None:
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(State.unload_calls, ["/unload?wait=5"], State.unload_calls)
        self.assertEqual(State.chat_calls, 1)            # 只发一次，不重试
        self.assertIn("reload-check 通过", result.stdout)
        self.assertIn("'391'", result.stdout)

    def test_first_request_failure_prints_the_body_and_fails(self) -> None:
        State.chat_failure = (503, {"error": {"type": "server_error",
                                              "message": "the engine process ended: exit code 1"}})
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(State.chat_calls, 1)            # 失败也不重试
        self.assertIn("HTTP 503", result.stderr)
        self.assertIn("exit code 1", result.stderr)
        self.assertIn("失败现场", result.stdout)

    def test_timeout_must_exceed_wait(self) -> None:
        result = self.run_check(RELOAD_UNLOAD_WAIT_S="90", RELOAD_UNLOAD_TIMEOUT_S="10")
        self.assertEqual(result.returncode, 1)           # SystemExit 字符串 → exit 1
        self.assertEqual(State.unload_calls, [])

    def test_missing_key_is_refused_before_any_call(self) -> None:
        result = self.run_check(STRATA_API_KEY="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("没有 API key", result.stderr)
        self.assertEqual(State.unload_calls, [])

    def test_unloaded_start_is_warmed_with_load(self) -> None:
        State.loaded = False
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(State.load_calls, 1)
        self.assertEqual(State.unload_calls, ["/unload?wait=5"])


class KeyFallbackTest(unittest.TestCase):
    """`client.api_key()` 的 docker 回退必须能显式关掉，否则测试结果取决于宿主上有没有跑着服务。"""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="fake-docker-")
        self.marker = os.path.join(self.tmp, "called")
        shim = os.path.join(self.tmp, "docker")
        with open(shim, "w", encoding="utf-8") as fh:
            fh.write(f'#!/bin/sh\necho "called" >> "{self.marker}"\n'
                     'echo "shim-key-0123456789abcdef"\n')
        os.chmod(shim, 0o755)
        self.env = {
            "PATH": self.tmp + os.pathsep + os.environ.get("PATH", ""),
            "STRATA_API_KEY": "",
        }

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _key(self, **extra: str) -> str:
        env = {**os.environ, **self.env, **extra}
        out = subprocess.run(
            [sys.executable, "-c", "import client;print(client.api_key())"],
            cwd=HERE, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_docker_fallback_is_used_by_default(self) -> None:
        self.assertEqual(self._key(), "shim-key-0123456789abcdef")
        self.assertTrue(os.path.exists(self.marker))

    def test_the_fallback_can_be_switched_off(self) -> None:
        self.assertEqual(self._key(STRATA_NO_DOCKER_KEY="1"), "")
        self.assertFalse(os.path.exists(self.marker), "开关关掉后不能再调用 docker")

    def test_false_is_not_a_switch_off(self) -> None:
        self.assertEqual(self._key(STRATA_NO_DOCKER_KEY="0"), "shim-key-0123456789abcdef")


if __name__ == "__main__":
    unittest.main(verbosity=2)
