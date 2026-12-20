#!/usr/bin/env python3
"""compose 回归：`strata` 必须保留 `gpus: all` 与三个显式 NVIDIA 设备。

背景（SIL-1041）：NVIDIA legacy hook 只把设备写进容器创建时的过滤规则，不写进 systemd
的 `50-DeviceAllow.conf`；宿主 `daemon-reload` 会按自己的清单重建过滤规则，NVIDIA 的
`195/507` 不在清单里，长跑容器就此失去 GPU。显式 `devices` 能让它们进入 `DeviceAllow`。

`gpu-watch` 旁证容器已移除（SIL-1111）：它是 per-cgroup 探测，证明不了主容器没掉设备，
首启下载期还会把 `api=down` 误报成故障并建议重启。设备失权改由 `healthcheck.py` 在
`strata` 容器内逐节点（nvidiactl / nvidia0 / nvidia-uvm）判定。

两层校验：

- 文本解析 `docker-compose.yml`（**不需要 docker CLI / daemon**）——这是主断言；
- 有 docker CLI 时再渲染一次 `docker compose config`，核对渲染结果。缺 CLI 时直接
  fail（不再静默 skip），因为这台机器的 compose 就是交付物，不能没有校验。

    pixi run test
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPOSE = os.path.join(ROOT, "docker-compose.yml")
SERVICES = ("strata",)
EXPECTED_DEVICES = ("/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm")
SERVICE_RE = re.compile(r"^  ([A-Za-z0-9_.-]+):\s*$")


def service_blocks(text: str) -> dict[str, str]:
    """按 `^  <name>:` 切出每个服务块（缩进 2 空格的顶层服务）。"""
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        match = SERVICE_RE.match(line)
        if match:
            current = match.group(1)
            blocks[current] = []
            continue
        if current is not None:
            blocks[current].append(line)
    return {name: "\n".join(lines) for name, lines in blocks.items()}


class ComposeTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.blocks = service_blocks(pathlib.Path(COMPOSE).read_text(encoding="utf-8"))

    def test_gpu_services_declare_gpus_all_and_the_three_devices(self) -> None:
        for name in SERVICES:
            self.assertIn(name, self.blocks, f"compose 里找不到服务 {name}")
            block = self.blocks[name]
            self.assertIn("gpus: all", block, f"{name} 缺 gpus: all")
            for dev in EXPECTED_DEVICES:
                self.assertIn(f"- {dev}:{dev}", block, f"{name} 缺显式设备 {dev}")

    def test_no_unverified_uvm_tools(self) -> None:
        # 只检查配置行；注释里说明「不要加 uvm-tools」是允许的
        for name, block in self.blocks.items():
            for line in block.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                self.assertNotIn("/dev/nvidia-uvm-tools", stripped, name)

    def test_idle_unload_does_not_take_the_gpu(self) -> None:
        block = self.blocks["idle-unload"]
        self.assertNotIn("gpus:", block)
        self.assertNotIn("devices:", block)

    def test_strata_passes_gpu_device_env_through(self) -> None:
        # 文档让用户用 STRATA_GPU_DEVICE 覆盖探测节点；compose 不透传时这个开关是假的。
        block = self.blocks["strata"]
        self.assertIn("STRATA_GPU_DEVICE:", block,
                      "strata 未透传 STRATA_GPU_DEVICE，healthcheck 的覆盖开关会静默失效")

    def test_strata_passes_kv_resident_through(self) -> None:
        # 4 路 × 128K 要靠 --kv-resident 把 KV 流到锁页内存；容器没有独立 env 通道，
        # 只能拼进 STRATA_SET。漏了这项，12G 卡上的 4 个 slot 会把专家缓存挤掉。
        block = self.blocks["strata"]
        self.assertIn("STRATA_KV_RESIDENT:", block, "strata 未透传 STRATA_KV_RESIDENT")
        self.assertIn("kv-resident=$STRATA_KV_RESIDENT", block,
                      "STRATA_KV_RESIDENT 没有拼进 STRATA_SET")


class ComposeRenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data: dict | None = None
        if not shutil.which("docker"):
            return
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
            raise AssertionError(f"docker compose config 渲染失败：{result.stderr.strip()[:400]}")
        cls.data = json.loads(result.stdout)

    def test_render_is_checked(self) -> None:
        if self.data is None:
            self.fail("缺少 docker CLI：无法校验 compose 渲染（文本断言已跑，但渲染校验不能静默跳过）")

    def test_rendered_gpu_services_keep_gpus_and_devices(self) -> None:
        if self.data is None:
            self.fail("缺少 docker CLI：无法校验 compose 渲染")
        for name in SERVICES:
            service = self.data["services"][name]
            self.assertTrue(service.get("gpus"), f"{name} 渲染后缺 gpus")
            targets = {d.get("target") for d in (service.get("devices") or [])}
            for dev in EXPECTED_DEVICES:
                self.assertIn(dev, targets, f"{name} 渲染后缺 {dev}")

    def test_rendered_idle_unload_stays_without_gpu(self) -> None:
        if self.data is None:
            self.fail("缺少 docker CLI：无法校验 compose 渲染")
        service = self.data["services"]["idle-unload"]
        self.assertFalse(service.get("gpus"))
        self.assertFalse(service.get("devices"))

    def test_rendered_kv_resident_reaches_strata_set(self) -> None:
        # 设了 STRATA_KV_RESIDENT=16384 之后，容器里必须真的拿到
        # STRATA_SET="kv-resident=16384"（entrypoint 只认 STRATA_SET 这一条通道）。
        env_file = tempfile.NamedTemporaryFile("w", delete=False, suffix=".env")
        env_file.close()
        try:
            result = subprocess.run(
                ["docker", "compose", "--env-file", env_file.name, "-f", COMPOSE,
                 "config", "--format", "json"],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
                env={**os.environ, "STRATA_KV_RESIDENT": "16384", "STRATA_SET": ""},
            )
        finally:
            os.unlink(env_file.name)
        self.assertEqual(result.returncode, 0, f"docker compose config 渲染失败：{result.stderr.strip()[:400]}")
        environment = json.loads(result.stdout)["services"]["strata"]["environment"]
        self.assertEqual(environment.get("STRATA_KV_RESIDENT"), "16384")
        self.assertEqual(environment.get("STRATA_SET", "").strip(), "kv-resident=16384")

    def test_rendered_default_keeps_strata_set_empty(self) -> None:
        # 默认（不设 STRATA_KV_RESIDENT）时 STRATA_SET 必须是空的，别给引擎塞个空参数
        if self.data is None:
            self.fail("缺少 docker CLI：无法校验 compose 渲染")
        environment = self.data["services"]["strata"]["environment"]
        self.assertEqual((environment.get("STRATA_KV_RESIDENT") or ""), "")
        self.assertEqual((environment.get("STRATA_SET") or "").strip(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
