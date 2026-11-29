#!/usr/bin/env python3
"""scripts/gpu_watch.py 的单元测试：不需要 GPU / docker。

回归点（SIL-1041）：
- 设备失权第一次出现就记 FIRST-FAIL，并保留首次失败时间；
- 连续 3 次失败才 ALERT，告警有间隔与次数上限（不刷屏、不成循环）；
- 恢复时记 RECOVERED 与失权时长，状态归零；
- 正常时每分钟一行，不产生告警。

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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "gpu_watch.py")
sys.path.insert(0, HERE)

import gpu_watch  # noqa: E402 - 单测与被测脚本同目录

T0 = 1_800_000_000.0        # 固定时间，便于断言 down_for_s


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:  # noqa: D401 - quiet test server
        pass

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        body = json.dumps({"loaded": False}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TickTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state = gpu_watch.WatchState()

    def tick(self, gpu_ok: bool, detail: str, api: str, now: float, loaded: bool | None = False) -> list[str]:
        return gpu_watch.tick(self.state, gpu_ok, detail, api, loaded, now)

    def test_healthy_tick_has_no_events(self) -> None:
        lines = self.tick(True, "ok", "ok", T0)
        self.assertEqual(len(lines), 1)
        self.assertIn("gpu=ok api=ok loaded=false", lines[0])
        self.assertNotIn("event=", lines[0])

    def test_first_failure_records_the_time(self) -> None:
        lines = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0)
        self.assertTrue(any("event=FIRST-FAIL" in line for line in lines))
        self.assertIn("hint=", "\n".join(lines))
        self.assertEqual(self.state.first_fail_at, T0)
        self.assertEqual(self.state.fail_streak, 1)

    def test_alert_only_after_three_failures(self) -> None:
        self.assertFalse(any("ALERT" in line for line in self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0)))
        self.assertFalse(any("ALERT" in line
                             for line in self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 60)))
        third = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 120)
        self.assertTrue(any("event=ALERT n=1/3" in line for line in third))

    def test_alerts_are_rate_limited_and_capped(self) -> None:
        for step in range(3):
            self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + step * 60)
        # 10 分钟内重复失败：不重复告警
        self.assertFalse(any("ALERT" in line
                             for line in self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 600)))
        # 每 30 分钟一次，最多 3 次
        second = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 120 + 1800)
        self.assertTrue(any("event=ALERT n=2/3" in line for line in second))
        third = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 120 + 3600)
        self.assertTrue(any("event=ALERT n=3/3" in line for line in third))
        fourth = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 120 + 5400)
        self.assertFalse(any("ALERT" in line for line in fourth))

    def test_recovery_reports_downtime_and_resets(self) -> None:
        self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0)
        self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 60)
        lines = self.tick(True, "ok", "ok", T0 + 500)
        recovered = [line for line in lines if "event=RECOVERED" in line]
        self.assertEqual(len(recovered), 1)
        self.assertIn("down_for_s=500", recovered[0])
        self.assertIsNone(self.state.first_fail_at)
        self.assertEqual(self.state.fail_streak, 0)
        self.assertEqual(self.state.alerts, 0)
        # 恢复后再次失权，重新记 FIRST-FAIL
        again = self.tick(False, "eperm(/dev/nvidiactl)", "ok", T0 + 600)
        self.assertTrue(any("event=FIRST-FAIL" in line for line in again))

    def test_api_down_also_counts_as_failure(self) -> None:
        lines = self.tick(True, "ok", "down", T0)
        self.assertTrue(any("api=down" in line for line in lines))
        self.assertIsNotNone(self.state.first_fail_at)
        # API 抖动不是设备失权，不能占掉设备快照槽位
        self.assertIsNone(self.state.device_first_fail_at)
        self.assertFalse(any("DEVICE-FIRST-FAIL" in line for line in lines))


class SnapshotTest(unittest.TestCase):
    def test_snapshot_records_cgroup_devices_and_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fd, dev = tempfile.mkstemp(prefix="fake-nvidiactl-")
            os.close(fd)
            try:
                text, path = gpu_watch.first_fail_snapshot(
                    [dev, "/definitely/not/here"], T0, tmp, bpftool=None)
            finally:
                os.unlink(dev)
            self.assertTrue(path, text)
            self.assertIn("/proc/self/cgroup", text)
            self.assertIn(f"{dev} inode=", text)
            self.assertIn("open=ok", text)
            self.assertIn("stat_failed", text)
            self.assertIn("SKIP:", text)
            self.assertIn("pixi run gpu-snapshot", text)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as fh:
                self.assertIn("time=", fh.read())

    def test_probe_once_writes_one_snapshot_per_failure_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = gpu_watch.WatchState()
            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                first = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0)
                second = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 60)
            self.assertTrue(any("event=FIRST-FAIL" in line for line in first))
            self.assertTrue(any("snapshot=" in line for line in first))
            self.assertFalse(any("snapshot=" in line for line in second))
            self.assertEqual(len(os.listdir(tmp)), 1)

            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(True, "ok")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                recovered = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 600)
            self.assertTrue(any("event=RECOVERED" in line for line in recovered))

            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 700)
            self.assertEqual(len(os.listdir(tmp)), 2)   # 新一段故障写新快照

    def test_api_downtime_does_not_consume_the_device_snapshot(self) -> None:
        # 回归（审计）：同一段故障先 api=down + gpu=ok，随后 gpu=eperm，仍必须写设备快照
        with tempfile.TemporaryDirectory() as tmp:
            state = gpu_watch.WatchState()
            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(True, "ok")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("down", None)):
                first = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0)
            self.assertTrue(any("event=FIRST-FAIL" in line for line in first))
            self.assertFalse(any("event=DEVICE-FIRST-FAIL" in line for line in first))
            self.assertFalse(any("snapshot=" in line for line in first))
            self.assertEqual(os.listdir(tmp), [])

            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                second = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 60)
            self.assertTrue(any("event=DEVICE-FIRST-FAIL" in line for line in second))
            self.assertTrue(any("snapshot=" in line for line in second))
            self.assertEqual(len(os.listdir(tmp)), 1)

            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                third = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 120)
            self.assertFalse(any("snapshot=" in line for line in third))
            self.assertEqual(len(os.listdir(tmp)), 1)

    def test_device_snapshot_reopens_after_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = gpu_watch.WatchState()
            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0)
            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(True, "ok")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 600)
            with mock.patch.object(gpu_watch, "probe_gpu", return_value=(False, "eperm(/dev/nvidiactl)")), \
                 mock.patch.object(gpu_watch, "api_state", return_value=("ok", False)):
                lines = gpu_watch.probe_once(state, ["/dev/nvidiactl"], "http://x", "/none", tmp, now=T0 + 700)
            self.assertTrue(any("snapshot=" in line for line in lines))
            self.assertEqual(len(os.listdir(tmp)), 2)

    def test_snapshot_notes_missing_bpftool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text, _ = gpu_watch.first_fail_snapshot([], T0, tmp, bpftool=None)
            self.assertIn("SKIP: bpftool not found", text)


class ProbeTest(unittest.TestCase):
    def test_probe_gpu_ok_and_missing(self) -> None:
        fd, path = tempfile.mkstemp(prefix="fake-nvidiactl-")
        os.close(fd)
        try:
            ok, detail = gpu_watch.probe_gpu([path])
            self.assertTrue(ok)
            self.assertEqual(detail, "ok")
        finally:
            os.unlink(path)
        ok, detail = gpu_watch.probe_gpu(["/definitely/not/here"])
        self.assertFalse(ok)
        self.assertIn("missing(", detail)

    def test_append_log_writes_every_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "gpu-watch.log")
            gpu_watch.append_log(path, ["a", "b"])
            gpu_watch.append_log(path, ["c"])
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines(), ["a", "b", "c"])

    def test_append_log_falls_back_when_path_is_unwritable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fallback = os.path.join(tmp, "fallback.log")
            gpu_watch.append_log("/definitely/not/here/gpu-watch.log", ["x"], fallback=fallback)
            with open(fallback, encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines(), ["x"])
            # path=None 时直接写 fallback
            gpu_watch.append_log(None, ["y"], fallback=fallback)
            with open(fallback, encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines(), ["x", "y"])


class CommandLineTest(unittest.TestCase):
    def test_once_records_a_line(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        fd, device = tempfile.mkstemp(prefix="fake-nvidiactl-")
        os.close(fd)
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, "gpu-watch.log")
            env = os.environ.copy()
            env.update({
                "STRATA_URL": f"http://127.0.0.1:{server.server_port}",
                "STRATA_GPU_DEVICES": device,
                "STRATA_GPU_WATCH_LOG": log,
            })
            try:
                result = subprocess.run([sys.executable, SCRIPT, "--once"], env=env,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("gpu=ok api=ok", result.stdout)
                with open(log, encoding="utf-8") as fh:
                    self.assertIn("gpu=ok api=ok", fh.read())
            finally:
                os.unlink(device)
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
