#!/usr/bin/env python3
"""scripts/healthcheck.py 的单元测试：不需要 GPU / docker。

覆盖 SIL-1041 的核心判定：
- 模型已卸载（loaded=false）但 API 与 GPU 都正常 → healthy（不能再误判 unhealthy）；
- GPU 设备打不开（EPERM / 缺失）→ unhealthy，输出里带 gpu=...；
- API 不可达 → unhealthy。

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

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "healthcheck.py")
sys.path.insert(0, HERE)

import healthcheck  # noqa: E402 - 单测与被测脚本同目录


class Api:
    health_status = 200
    health_body: dict | None = {"loaded": False}
    status_body: dict = {"loaded": False}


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

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if self.path == "/health":
            self._send(Api.health_status, Api.health_body or {})
        elif self.path == "/v1/status":
            self._send(200, Api.status_body)
        else:
            self._send(404, {"error": "not found"})


class HealthcheckTest(unittest.TestCase):
    def setUp(self) -> None:
        Api.health_status = 200
        Api.health_body = {"loaded": False}
        Api.status_body = {"loaded": False}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        fd, self.device = tempfile.mkstemp(prefix="fake-nvidiactl-")
        os.close(fd)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        os.unlink(self.device)

    def run_cli(self, device: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, SCRIPT, "--url", self.url, "--gpu-device", device or self.device],
            capture_output=True, text=True, timeout=10,
        )

    def test_unloaded_model_with_working_gpu_is_healthy(self) -> None:
        # 正常卸载：loaded=false，但 API 与 GPU 都在 → 必须 healthy
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("api=ok", result.stdout)
        self.assertIn("gpu=ok", result.stdout)
        self.assertIn("loaded=false", result.stdout)

    def test_loaded_model_with_working_gpu_is_healthy(self) -> None:
        Api.health_body = {"loaded": True}
        result = self.run_cli()
        self.assertEqual(result.returncode, 0)
        self.assertIn("loaded=true", result.stdout)

    def test_missing_gpu_device_is_unhealthy(self) -> None:
        result = self.run_cli(device=os.path.join(tempfile.gettempdir(), "no-such-nvidiactl"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("gpu=missing", result.stdout)

    def test_partial_device_allow_is_unhealthy(self) -> None:
        # `50-DeviceAllow.conf` 部分生效（有 nvidiactl 缺 uvm）时引擎重载会失败：
        # 只探 nvidiactl 会漏判，必须逐个节点检查。
        missing = os.path.join(tempfile.gettempdir(), "no-such-nvidia-uvm")
        result = self.run_cli(device=f"{self.device},{missing}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("gpu=missing(", result.stdout)
        self.assertIn("no-such-nvidia-uvm", result.stdout)

    def test_all_devices_present_is_healthy(self) -> None:
        fd, second = tempfile.mkstemp(prefix="fake-nvidia-uvm-")
        os.close(fd)
        try:
            result = self.run_cli(device=f"{self.device},{second}")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("gpu=ok", result.stdout)
        finally:
            os.unlink(second)

    def test_api_down_is_unhealthy(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn("api=down", result.stdout)

    def test_health_body_without_loaded_falls_back_to_status(self) -> None:
        Api.health_body = {}
        Api.status_body = {"loaded": True}
        result = self.run_cli()
        self.assertEqual(result.returncode, 0)
        self.assertIn("loaded=true", result.stdout)

    def test_old_image_without_health_falls_back_to_status(self) -> None:
        # 旧镜像没有 /health（404）：只要 /v1/status 通，仍是 healthy
        Api.health_status = 404
        Api.status_body = {"loaded": True}
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("api=ok", result.stdout)
        self.assertIn("loaded=true", result.stdout)


class EvaluateTest(unittest.TestCase):
    def test_evaluate_matrix(self) -> None:
        self.assertEqual(healthcheck.evaluate("ok", "ok", False)[0], 0)
        self.assertEqual(healthcheck.evaluate("ok", "ok", None)[0], 0)
        code, line = healthcheck.evaluate("ok", "eperm", False)
        self.assertEqual(code, 1)
        self.assertIn("gpu=eperm", line)
        self.assertIn("relaunch is impossible", line)
        self.assertEqual(healthcheck.evaluate("down", "ok", None)[0], 1)
        self.assertEqual(healthcheck.evaluate("down", "eperm", None)[0], 1)

    def test_gpu_state_missing_and_ok(self) -> None:
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            self.assertEqual(healthcheck.gpu_state(path), "ok")
        finally:
            os.unlink(path)
        self.assertEqual(healthcheck.gpu_state("/definitely/not/here"), "missing")

    def test_probe_gpu_reports_the_failing_node(self) -> None:
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            self.assertEqual(healthcheck.probe_gpu([path]), "ok")
            detail = healthcheck.probe_gpu([path, "/definitely/not/here"])
            self.assertTrue(detail.startswith("missing("), detail)
            self.assertIn("/definitely/not/here", detail)
        finally:
            os.unlink(path)

    def test_device_list_ignores_blanks(self) -> None:
        self.assertEqual(healthcheck._device_list("/a, ,/b,"), ["/a", "/b"])

    def test_empty_device_list_falls_back_to_defaults(self) -> None:
        # 空值（.env 里写 `STRATA_GPU_DEVICE=`）不能变成「一个设备都不查」→ healthy。
        expected = ["/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm"]
        self.assertEqual(healthcheck._device_list(""), expected)
        self.assertEqual(healthcheck._device_list(" , "), expected)
        self.assertEqual(healthcheck._device_list("   "), expected)
        self.assertTrue(healthcheck._device_list(""))

    def test_probe_gpu_fails_closed_on_empty_list(self) -> None:
        # 空列表自身必须判失败，不能靠“没进循环”就当 healthy
        self.assertNotEqual(healthcheck.probe_gpu([]), "ok")
        self.assertIn("no-device-configured", healthcheck.probe_gpu([]))
        self.assertNotEqual(
            healthcheck.evaluate("ok", healthcheck.probe_gpu([]), False)[0], 0
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
