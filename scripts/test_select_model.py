#!/usr/bin/env python3
"""`pixi run model-*` 写进 `.env` 的值（不需要 docker / GPU）。

把 `scripts/select_model.sh` 和一个临时项目目录一起跑：PATH 里不给 docker，脚本会停在
「docker daemon 不可达，只改好了 .env」，所以这里测的是**改写 .env 的那一段**，不会真的
重建容器。

守住的约定：

- 35B 的默认是 4 路 × 128K + q4_0 KV + kv-resident 16384（和 2 路 × 256K 一样的 KV 预算）；
- 换到 Flash / Inkling 时写回各档位自己的值 —— 尤其 Inkling 的引擎不收 q4_0；
- 用户手调过的值（比如 STRATA_PARALLEL=8、STRATA_KV=k8v4）一律不被顶掉。
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "select_model.sh")
ENV_EXAMPLE = os.path.join(ROOT, ".env.example")

# 脚本会用到的宿主工具；故意不含 docker
TOOLS = ("bash", "grep", "sed", "cut", "tail", "dirname", "tr")


def read_env(path: pathlib.Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


class SelectModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="select-model-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "scripts").mkdir()
        shutil.copy(SCRIPT, self.tmp / "scripts" / "select_model.sh")
        shutil.copy(ENV_EXAMPLE, self.tmp / ".env.example")
        shutil.copy(ENV_EXAMPLE, self.tmp / ".env")
        # 只放脚本需要的工具，不放 docker（脚本据此停在改写 .env 之后）
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for tool in TOOLS:
            found = shutil.which(tool)
            if found:
                (self.bin / tool).symlink_to(found)

    def run_model(self, which: str) -> dict[str, str]:
        result = subprocess.run(
            ["bash", "scripts/select_model.sh", which],
            cwd=self.tmp, capture_output=True, text=True, timeout=60,
            env={**os.environ, "PATH": str(self.bin)},
        )
        self.assertEqual(result.returncode, 0, f"{which} 失败：{result.stderr}{result.stdout}")
        return read_env(self.tmp / ".env")

    def test_35b_writes_four_slots_of_128k(self) -> None:
        env = self.run_model("35b")
        self.assertEqual(env["STRATA_FAMILY"], "qwen4-35b-a3b")
        self.assertEqual(env["STRATA_MODEL"], "UD-Q4_K_XL")
        self.assertEqual(env["STRATA_CONTEXT"], "128k")
        self.assertEqual(env["STRATA_PARALLEL"], "4")
        self.assertEqual(env["STRATA_KV"], "q4_0")
        self.assertEqual(env["STRATA_KV_RESIDENT"], "16384")

    def test_inkling_does_not_keep_q4_0_kv(self) -> None:
        self.run_model("35b")
        env = self.run_model("inkling")
        self.assertEqual(env["STRATA_FAMILY"], "inkling-2-mini")
        self.assertEqual(env["STRATA_CONTEXT"], "32k")
        self.assertEqual(env["STRATA_KV"], "int8")
        self.assertEqual(env["STRATA_PARALLEL"], "")
        self.assertEqual(env["STRATA_KV_RESIDENT"], "")

    def test_flash_does_not_keep_q4_0_kv(self) -> None:
        self.run_model("35b")
        env = self.run_model("flash")
        self.assertEqual(env["STRATA_CONTEXT"], "128k")
        self.assertEqual(env["STRATA_KV"], "int8")
        self.assertEqual(env["STRATA_PARALLEL"], "")
        self.assertEqual(env["STRATA_KV_RESIDENT"], "")

    def test_hand_tuned_values_are_kept(self) -> None:
        env_path = self.tmp / ".env"
        text = env_path.read_text(encoding="utf-8")
        text = text.replace("STRATA_KV=int8", "STRATA_KV=k8v4")
        text = text.replace("STRATA_PARALLEL=\n", "STRATA_PARALLEL=8\n")
        text = text.replace("STRATA_CONTEXT=128k", "STRATA_CONTEXT=64k")
        env_path.write_text(text, encoding="utf-8")
        env = self.run_model("35b")
        self.assertEqual(env["STRATA_KV"], "k8v4")
        self.assertEqual(env["STRATA_PARALLEL"], "8")
        self.assertEqual(env["STRATA_CONTEXT"], "64k")


if __name__ == "__main__":
    unittest.main(verbosity=2)
