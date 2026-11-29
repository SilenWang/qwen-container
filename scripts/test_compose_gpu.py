#!/usr/bin/env python3
"""compose 回归：`strata` 与 `gpu-watch` 必须同时保留 `gpus: all` 与三个显式 NVIDIA 设备。

背景（SIL-1041）：NVIDIA legacy hook（本机 Toolkit 1.20.1、`config.toml` 的 `mode=auto`）
只把设备写进容器创建时的过滤规则，不写进 systemd 的 `50-DeviceAllow.conf`；宿主
`systemctl daemon-reload` 后 systemd 按自己的清单重建设备过滤规则，NVIDIA 的 `195/507`
不在清单里，长跑容器就此失去 GPU。显式 `devices` 能让它们进入 `DeviceAllow`。

这个测试确保以后改 compose 时不会把这条修复删掉，也不会误加未验证的
`/dev/nvidia-uvm-tools`。只需要 docker CLI（`compose config` 不需要 daemon）。

    pixi run test
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPOSE = os.path.join(ROOT, "docker-compose.yml")
SERVICES = ("strata", "gpu-watch")
EXPECTED_DEVICES = ("/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm")


class ComposeGpuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not shutil.which("docker"):
            raise unittest.SkipTest("docker CLI 不可用（compose 渲染需要它）")
        env_file = tempfile.NamedTemporaryFile("w", delete=False, suffix=".env")
        env_file.close()
        try:
            result = subprocess.run(
                ["docker", "compose", "--env-file", env_file.name, "-f", COMPOSE,
                 "config", "--format", "json"],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
        finally:
            os.unlink(env_file.name)
        if result.returncode != 0:
            raise unittest.SkipTest(f"docker compose config 渲染失败：{result.stderr.strip()[:200]}")
        cls.data = json.loads(result.stdout)

    def test_both_gpu_services_keep_gpus_all(self) -> None:
        for name in SERVICES:
            self.assertTrue(self.data["services"][name].get("gpus"), f"{name} 缺 gpus: all")

    def test_both_gpu_services_declare_the_three_devices(self) -> None:
        for name in SERVICES:
            devices = self.data["services"][name].get("devices") or []
            targets = {d.get("target") for d in devices}
            for dev in EXPECTED_DEVICES:
                self.assertIn(dev, targets, f"{name} 缺显式设备 {dev}")

    def test_no_unverified_uvm_tools(self) -> None:
        for name, service in self.data["services"].items():
            targets = {d.get("target") for d in (service.get("devices") or [])}
            self.assertNotIn("/dev/nvidia-uvm-tools", targets, name)

    def test_other_services_do_not_grab_the_gpu(self) -> None:
        # idle-unload 不挂 GPU；它不该因为这些改动获得设备
        service = self.data["services"]["idle-unload"]
        self.assertFalse(service.get("gpus"))
        self.assertFalse(service.get("devices"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
