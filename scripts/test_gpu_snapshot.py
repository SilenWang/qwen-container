#!/usr/bin/env python3
"""scripts/gpu-snapshot.sh 的回归测试：不需要 docker / GPU / 宿主权限。

用 PATH 里的假 docker / bpftool / nvidia-smi / dmesg 模拟一份「设备 cgroup 拒绝」的现场，
断言取证文件确实包含：DeviceRequests、主进程 cgroup、bpftool 白名单、设备 inode 与
open errno、以及缺失工具/无权限的明确降级（SKIP / NO-PERM）。

    pixi run test
"""

from __future__ import annotations

import glob
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

FAKE_DOCKER = r'''#!/usr/bin/env bash
case "$*" in
  "inspect qwen-strata") exit 0 ;;
  *"DeviceRequests"*) echo 'DeviceRequests=[{"Count":-1,"Capabilities":[["gpu"]],"Options":{}}]' ;;
  *"Privileged"*) echo "Id=abc Pid=4242 Status=running CgroupParent= Privileged=false" ;;
  *"Health"*) echo 'Health={"Status":"unhealthy","FailingStreak":124}' ;;
  "inspect -f {{.State.Pid}} qwen-strata") echo 4242 ;;
  "exec qwen-strata test -x "*) exit 0 ;;
  "exec qwen-strata sh -lc "*) echo "604 crw-rw-rw- 1 root root 195, 255 /dev/nvidiactl"; echo "self cgroup:"; echo "0::/docker/abc" ;;
  "exec qwen-strata /opt/"*) echo "/dev/nvidiactl open=errno=1(Operation not permitted)"; echo "/dev/null open=ok" ;;
  events*) : ;;
  *) exit 0 ;;
esac
'''

FAKE_BPFTOOL = r'''#!/usr/bin/env bash
case "$*" in
  "cgroup show "*) echo "prog id 42" ;;
  "prog show") echo "42: cgroup_device name device_filter" ;;
  *) exit 0 ;;
esac
'''

FAKE_NVIDIA_SMI = r'''#!/usr/bin/env bash
echo "NVIDIA GeForce RTX 3060, 12288 MiB, 350 MiB, 580.178.04, P8, 40"
'''

FAKE_DMESG = r'''#!/usr/bin/env bash
exit 1
'''

FAKE_SYSTEMCTL = r'''#!/usr/bin/env bash
case "$*" in
  "show docker-abc.scope -p DevicePolicy -p DeviceAllow")
    echo "DevicePolicy=closed"
    echo "DeviceAllow=/dev/char/195:255 rwm /dev/char/195:0 rwm /dev/char/507:0 rwm" ;;
  *) exit 1 ;;
esac
'''


class GpuSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="gpu-snapshot-")
        shutil.copytree(HERE, os.path.join(self.tmp, "scripts"))
        fake_bin = pathlib.Path(self.tmp, "fakebin")
        fake_bin.mkdir()
        for name, content in (
            ("docker", FAKE_DOCKER),
            ("bpftool", FAKE_BPFTOOL),
            ("nvidia-smi", FAKE_NVIDIA_SMI),
            ("dmesg", FAKE_DMESG),
            ("systemctl", FAKE_SYSTEMCTL),
        ):
            path = fake_bin / name
            path.write_text(content, encoding="utf-8")
            path.chmod(0o755)
        transient = pathlib.Path(self.tmp, "transient", "docker-abc.scope.d")
        transient.mkdir(parents=True)
        (transient / "50-DevicePolicy.conf").write_text("DevicePolicy=closed\n", encoding="utf-8")
        (transient / "50-DeviceAllow.conf").write_text(
            "DeviceAllow=/dev/char/195:255 rwm\n"
            "DeviceAllow=/dev/char/195:0 rwm\n"
            "DeviceAllow=/dev/char/507:0 rwm\n", encoding="utf-8")
        self.transient = pathlib.Path(self.tmp, "transient")
        self.env = os.environ.copy()
        self.env["PATH"] = f"{fake_bin}:/usr/bin:/bin"
        self.env["STRATA_SYSTEMD_TRANSIENT_DIR"] = str(self.transient)
        self.script = os.path.join(self.tmp, "scripts", "gpu-snapshot.sh")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_snapshot(self, extra_env: dict[str, str] | None = None) -> tuple[subprocess.CompletedProcess[str], str]:
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            ["bash", self.script, "--pid", "1", "--scope", "docker-abc.scope"],
            cwd=self.tmp, env=env, capture_output=True, text=True, timeout=60,
        )
        files = sorted(glob.glob(os.path.join(self.tmp, "output", "gpu-snapshot-*.txt")))
        self.assertTrue(files, result.stdout + result.stderr)
        with open(files[-1], encoding="utf-8") as fh:
            return result, fh.read()

    def test_collects_cgroup_ebpf_devices_and_errors(self) -> None:
        result, text = self.run_snapshot()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DeviceRequests=", text)
        self.assertIn("Privileged=false", text)
        self.assertIn("/proc/1/cgroup", text)
        self.assertIn("prog id 42", text)
        self.assertIn("/dev/nvidiactl open=errno=1(Operation not permitted)", text)
        self.assertIn("/dev/null open=ok", text)
        self.assertIn("/dev/nvidia*", text)

    def test_collects_the_systemd_scope_device_policy(self) -> None:
        _, text = self.run_snapshot()
        self.assertIn("systemd scope 的设备策略", text)
        self.assertIn("DevicePolicy=closed", text)
        self.assertIn("195:255", text)
        self.assertIn("50-DevicePolicy.conf", text)
        self.assertIn("50-DeviceAllow.conf", text)

    def test_degrades_explicitly_when_permissions_are_missing(self) -> None:
        _, text = self.run_snapshot()
        # 假 dmesg 返回 1 → 必须写 NO-PERM 并给出最小 root 命令
        self.assertIn("NO-PERM", text)
        self.assertIn("sudo dmesg -T", text)

    def test_degrades_when_systemd_scope_is_unreadable(self) -> None:
        systemctl = os.path.join(self.tmp, "fakebin", "systemctl")
        pathlib.Path(systemctl).write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        shutil.rmtree(self.transient, ignore_errors=True)
        _, text = self.run_snapshot()
        self.assertIn("systemctl show docker-abc.scope 被拒", text)
        self.assertIn("读不了", text)
        # 两个 NO-PERM 分支都要给出可直接复制的最小命令
        self.assertIn("sudo systemctl show docker-abc.scope -p DevicePolicy -p DeviceAllow", text)
        self.assertIn("sudo cat ", text)
        self.assertIn("50-DeviceAllow.conf", text)

    def test_degrades_explicitly_when_bpftool_is_missing(self) -> None:
        os.unlink(os.path.join(self.tmp, "fakebin", "bpftool"))
        _, text = self.run_snapshot()
        self.assertIn("SKIP: 没有 bpftool", text)

    def test_changing_events_are_not_truncated_and_are_read_only(self) -> None:
        _, text = self.run_snapshot()
        self.assertIn("最近 24 小时容器事件", text)
        source = pathlib.Path(self.script).read_text(encoding="utf-8")
        for forbidden in ("docker restart", "docker compose restart", "compose up", "compose rm",
                          "docker rm ", "docker kill", "docker run "):
            self.assertNotIn(forbidden, source, forbidden)

    def test_warns_when_running_inside_a_container(self) -> None:
        marker = os.path.join(self.tmp, "dockerenv")
        pathlib.Path(marker).write_text("", encoding="utf-8")
        _, text = self.run_snapshot({"STRATA_DOCKERENV": marker})
        self.assertIn("WARNING", text)
        self.assertIn("请到宿主机上执行", text)

    def test_no_warning_on_the_host(self) -> None:
        missing = os.path.join(self.tmp, "no-dockerenv-here")
        _, text = self.run_snapshot({"STRATA_DOCKERENV": missing})
        self.assertNotIn("WARNING", text)

    def test_help_prints_only_the_header(self) -> None:
        result = subprocess.run(["bash", self.script, "--help"], cwd=self.tmp,
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn("宿主机侧一键只读取证", result.stdout)
        self.assertNotIn("set -uo pipefail", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
