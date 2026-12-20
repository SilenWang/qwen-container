#!/usr/bin/env python3
"""并发槽位自查：`/slots` 应看到 STRATA_PARALLEL 个 slot，每槽 n_ctx = STRATA_CONTEXT。

    pixi run slots

引擎里 `--parallel N`（单卡上就是引擎的 `--batch N`）展开成 N 个 slot，**每个 slot 的上下文
就是 `--max-context` 的值**，不是被 N 等分。所以 4 路 × 128K 的验收标准是「4 个 slot、每槽
131072」，而不是「4 个 32768」——这是本脚本唯一要区分的事。

模型被 idle-unload 卸载后 `/slots` 返回空数组（不是故障）：先发一次请求（`pixi run smoke`）
把模型加载起来再查。退出码非 0 表示和 `.env` 里的期望不一致。
"""

from __future__ import annotations

import os
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import client as c  # noqa: E402

KIB = 1024


def parse_context(text: str) -> int | None:
    """`128k` / `256K` / `131072` / 空 -> token 数（空 = 不校验）。"""
    raw = (text or "").strip().lower()
    if not raw or raw == "auto":
        return None
    try:
        if raw.endswith("k"):
            return int(float(raw[:-1]) * KIB)
        if raw.endswith("m"):
            return int(float(raw[:-1]) * KIB * KIB)
        return int(raw)
    except ValueError:
        return None


def slot_report(slots: list) -> list[tuple[int, int]]:
    """[(slot id, n_ctx), ...]；不是 dict 的条目跳过。"""
    out = []
    for slot in slots:
        if isinstance(slot, dict):
            out.append((int(slot.get("id", -1)), int(slot.get("n_ctx") or 0)))
    return out


def problems(slots: list, want_slots: int | None, want_ctx: int | None) -> list[str]:
    """和 `.env` 的期望比对；返回人话的问题列表（空 = 通过）。"""
    report = slot_report(slots)
    if not report:
        return ["/slots 为空：模型已卸载（空闲释放）或还没加载，先发一次请求（pixi run smoke）再查"]
    found: list[str] = []
    if want_slots is not None and len(report) != want_slots:
        found.append(f"slot 数 {len(report)}，期望 {want_slots}（STRATA_PARALLEL）")
    if want_ctx is not None:
        wrong = sorted({ctx for _, ctx in report if ctx != want_ctx})
        if wrong:
            found.append(f"n_ctx={wrong} 与期望 {want_ctx} 不符（{os.environ.get('STRATA_CONTEXT', '')}）")
    return found


def main() -> int:
    c.load_env()
    want_ctx = parse_context(os.environ.get("STRATA_CONTEXT", ""))
    raw_parallel = os.environ.get("STRATA_PARALLEL", "").strip()
    want_slots = int(raw_parallel) if raw_parallel.isdigit() else None
    print(
        "配置："
        f"family={os.environ.get('STRATA_FAMILY', 'qwen')} "
        f"context={os.environ.get('STRATA_CONTEXT', '自动')} "
        f"parallel={raw_parallel or '自动'} "
        f"kv={os.environ.get('STRATA_KV', 'int8')}"
    )

    try:
        slots = c.request("/slots", c.api_key(), timeout=30)
    except urllib.error.HTTPError as exc:
        print(f"!! 查 /slots 失败：HTTP {exc.code} {exc.reason}")
        if exc.code == 401:
            print("   key 不对或没取到：`pixi run key` 打印当前 key，填进 .env 的 STRATA_API_KEY")
        return 1
    except Exception as exc:  # noqa: BLE001 - 连不上就是还没起来，照原样说明
        print(f"!! 查 /slots 失败：{exc}")
        print(f"   服务地址 {c.base_url()}；容器没起就先 `pixi run up`，等 `pixi run ps` 显示 healthy")
        return 1
    if not isinstance(slots, list):
        print(f"!! /slots 返回的结构不认识：{slots!r}")
        return 1

    report = slot_report(slots)
    if not report:
        print("/slots 为空：模型当前是卸载状态（STRATA_IDLE_UNLOAD_S 到期），或还在加载")
        print("先发一次请求把它加载起来（pixi run smoke），再跑一次 pixi run slots")
        return 1

    for slot_id, n_ctx in report:
        print(f"  slot {slot_id}: n_ctx={n_ctx}")
    if len(report) > 1:
        print(f"共 {len(report)} 个 slot，每槽 n_ctx={sorted({ctx for _, ctx in report})}")

    found = problems(slots, want_slots, want_ctx)
    if found:
        print("\n===== 槽位自查 不通过 =====")
        for line in found:
            print(f"  - {line}")
        print("改了 .env 之后要用 `pixi run recreate` 生效（`pixi run restart` 不重读 .env）")
        return 1
    print("\n===== 槽位自查 通过 =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
