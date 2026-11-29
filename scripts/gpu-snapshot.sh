#!/usr/bin/env bash
# 宿主机侧一键只读取证：GPU 设备失权（FIRST-FAIL）后，抓主容器的 cgroup / eBPF 白名单 /
# 设备 inode / DeviceRequests。不重启、不重建、不改任何配置；工具缺失或无权限时明确记
# SKIP / NO-PERM，把缺口留在文件里。
#
#   pixi run gpu-snapshot
#   bash scripts/gpu-snapshot.sh --print
#   bash scripts/gpu-snapshot.sh --pid <host-pid>     # 手动指定主进程 PID
#   bash scripts/gpu-snapshot.sh --scope docker-<cid>.scope
#
# 必须在宿主机上跑（需要 docker CLI 读容器；不需要 docker socket 挂进容器，也不需要 privileged）。
# 在容器里跑时会打印 WARNING：结果不是宿主视角。STRATA_DOCKERENV 可覆盖 /.dockerenv 的检测路径。
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"
# shellcheck source=lib.sh
. "$HERE/scripts/lib.sh"
load_env "$HERE"

CID="${STRATA_CONTAINER:-qwen-strata}"
DOCKERENV="${STRATA_DOCKERENV:-/.dockerenv}"
TRANSIENT_DIR="${STRATA_SYSTEMD_TRANSIENT_DIR:-/run/systemd/transient}"
PID_OVERRIDE=""
SCOPE_OVERRIDE=""
PRINT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --pid) PID_OVERRIDE="${2:-}"; shift 2 ;;
    --scope) SCOPE_OVERRIDE="${2:-}"; shift 2 ;;
    --print) PRINT=1; shift ;;
    -h | --help) sed -n '2,10p' "$0"; exit 0 ;;
    *) shift ;;
  esac
done

OUT_DIR="$HERE/output"
mkdir -p "$OUT_DIR" 2>/dev/null || OUT_DIR="$PWD"
FILE="$OUT_DIR/gpu-snapshot-$(date -u +%Y%m%dT%H%M%SZ).txt"

sec() { printf '\n== %s ==\n' "$*"; }
run() { "$@" 2>&1 | sed 's/^/  /'; }
skip() { echo "  SKIP: $*"; }
noperm() { echo "  NO-PERM: $*"; }
have() { command -v "$1" >/dev/null 2>&1; }

{
  sec "时间 / 主机"
  echo "  $(date -Is)  host=$(hostname)  kernel=$(uname -r)"
  if [ -e "$DOCKERENV" ]; then
    echo "  WARNING: $DOCKERENV 存在 —— 当前在容器里运行，下面标「宿主」的视角其实来自这个容器；请到宿主机上执行本脚本。"
  fi

  sec "容器与设备请求（DeviceRequests / Devices / Privileged）"
  if have docker && docker inspect "$CID" >/dev/null 2>&1; then
    run docker inspect "$CID" --format 'Id={{.Id}} Pid={{.State.Pid}} Status={{.State.Status}} CgroupParent={{.HostConfig.CgroupParent}} Privileged={{.HostConfig.Privileged}}'
    run docker inspect "$CID" --format 'DeviceRequests={{json .HostConfig.DeviceRequests}}'
    run docker inspect "$CID" --format 'Devices={{json .HostConfig.Devices}}'
    run docker inspect "$CID" --format 'Health={{json .State.Health}}'
  else
    skip "docker 不可达或没有容器 $CID（在宿主机上运行本脚本）"
  fi

  PID="${PID_OVERRIDE:-}"
  if [ -z "$PID" ] && have docker; then
    PID="$(docker inspect -f '{{.State.Pid}}' "$CID" 2>/dev/null || true)"
  fi

  sec "主进程 cgroup（/proc/$PID/cgroup）"
  CGROUP_PATH=""
  if [ -n "$PID" ] && [ -r "/proc/$PID/cgroup" ]; then
    run cat "/proc/$PID/cgroup"
    CGROUP_PATH="$(awk -F: '$1 == "0" {print $3}' "/proc/$PID/cgroup" 2>/dev/null | head -1)"
    run grep -E '^(Name|Pid|NSpid|Uid|Gid):' "/proc/$PID/status"
  else
    noperm "读不了 /proc/${PID:-?}/cgroup（用 --pid 指定宿主 PID，或需要 root）"
  fi

  sec "cgroup 目录（设备白名单所在的 scope）"
  if [ -n "$CGROUP_PATH" ] && [ -d "/sys/fs/cgroup$CGROUP_PATH" ]; then
    run ls -la "/sys/fs/cgroup$CGROUP_PATH"
    [ -r "/sys/fs/cgroup$CGROUP_PATH/cgroup.controllers" ] && run cat "/sys/fs/cgroup$CGROUP_PATH/cgroup.controllers"
  else
    skip "cgroup 路径不可读：${CGROUP_PATH:-unknown}"
  fi

  sec "systemd scope 的设备策略（DevicePolicy / DeviceAllow；决定 daemon-reload 后是否丢设备）"
  SCOPE="${SCOPE_OVERRIDE:-}"
  if [ -z "$SCOPE" ] && [ -n "${CGROUP_PATH:-}" ]; then
    SCOPE="$(basename "$CGROUP_PATH")"
  fi
  if [ -n "$SCOPE" ] && [ "$SCOPE" != "/" ]; then
    if have systemctl; then
      if systemctl show "$SCOPE" -p DevicePolicy -p DeviceAllow >/dev/null 2>&1; then
        run systemctl show "$SCOPE" -p DevicePolicy -p DeviceAllow
      else
        noperm "systemctl show $SCOPE 被拒（需要 root 或 systemd 会话）"
        echo "    最小命令：sudo systemctl show $SCOPE -p DevicePolicy -p DeviceAllow"
      fi
    else
      skip "没有 systemctl"
    fi
    for f in "$TRANSIENT_DIR/$SCOPE.d/50-DevicePolicy.conf" "$TRANSIENT_DIR/$SCOPE.d/50-DeviceAllow.conf"; do
      if [ -r "$f" ]; then
        echo "  --- $f"
        run cat "$f"
      else
        noperm "读不了 $f（systemd transient drop-in，需要 root）"
        echo "    最小命令：sudo cat $f"
      fi
    done
  else
    skip "拿不到 scope 名（可用 --scope docker-<cid>.scope 指定）"
  fi

  sec "eBPF 设备白名单（bpftool；缺失或无权限会明确记录）"
  if have bpftool; then
    if [ -n "$CGROUP_PATH" ] && [ -d "/sys/fs/cgroup$CGROUP_PATH" ]; then
      if bpftool cgroup show "/sys/fs/cgroup$CGROUP_PATH" >/dev/null 2>&1; then
        run bpftool cgroup show "/sys/fs/cgroup$CGROUP_PATH"
        echo "  --- prog show（找 device / cgroup_device 类型）"
        bpftool prog show 2>&1 | grep -E '^[[:space:]]*[0-9]+:|device|cgroup' | head -40 | sed 's/^/  /'
        echo "  --- 提示：bpftool prog dump xlated id <id> | grep -i 195（需要 root）"
      else
        noperm "bpftool cgroup show 被拒（需要 root / CAP_BPF）"
      fi
    else
      skip "没有可读的 cgroup 路径"
    fi
  else
    skip "没有 bpftool（Debian/Ubuntu: apt install linux-tools-common linux-tools-\$(uname -r)）"
  fi

  sec "NVIDIA 设备节点 inode（宿主）"
  if ls -li /dev/nvidia* >/dev/null 2>&1; then
    run ls -li /dev/nvidia*
  else
    noperm "ls /dev/nvidia* 失败"
  fi

  sec "主容器内：设备 inode、/proc/self/cgroup 与 open errno（只读）"
  if have docker && docker inspect "$CID" >/dev/null 2>&1; then
    run docker exec "$CID" sh -lc 'ls -li /dev/nvidia* 2>/dev/null; echo "self cgroup:"; cat /proc/self/cgroup'
    PY=/opt/strata/terminal/python/bin/python3
    if docker exec "$CID" test -x "$PY" >/dev/null 2>&1; then
      run docker exec "$CID" "$PY" -c 'import os
for d in ("/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm", "/dev/null"):
    try:
        fd = os.open(d, os.O_RDONLY)
        os.close(fd)
        print(d, "open=ok")
    except OSError as e:
        print(d, "open=errno=%d(%s)" % (e.errno, e.strerror))'
    else
      skip "容器内没有 $PY（镜像版本不同？）"
    fi
  else
    skip "容器不可用，跳过容器内取证"
  fi

  sec "最近 24 小时容器事件（die / oom / kill / destroy / restart，不截断）"
  if have docker && command -v timeout >/dev/null 2>&1; then
    timeout 5 docker events --since 24h --filter container="$CID" \
      --filter event=die --filter event=oom --filter event=kill \
      --filter event=destroy --filter event=restart \
      --format '{{.Time}} {{.Action}} name={{.Actor.Attributes.name}} exit={{.Actor.Attributes.exitCode}}' 2>&1 \
      | sed 's/^/  /'
  else
    skip "docker 或 timeout 不可用"
  fi

  sec "宿主 GPU"
  if have nvidia-smi; then
    run nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version,pstate,temperature.gpu --format=csv
  else
    skip "宿主没有 nvidia-smi"
  fi

  sec "内核日志（NVRM / Xid / OOM）"
  if dmesg -T >/dev/null 2>&1; then
    dmesg -T 2>/dev/null | grep -i -E 'NVRM|Xid|fallen off|killed process|out of memory|oom' | tail -60 | sed 's/^/  /'
  else
    noperm "读不了 dmesg；最小命令：sudo dmesg -T | grep -i -E 'NVRM|Xid|fallen off|killed process|out of memory|oom' | tail -60"
  fi

  sec "怎么用这份输出"
  cat <<'TIP'
  1. 对比 DeviceRequests 与 bpftool cgroup show：白名单还在但没放行 195/507 → 规则内容被改；
     整个 filter 不见了 → 有人重挂了 cgroup 策略。
  2. 对比宿主与容器内 /dev/nvidia* inode：不一致 → 设备节点被替换。
  3. 容器内 open=errno=1(Operation not permitted) 而 /dev/null open=ok → 设备 cgroup 拒绝。
  4. 在重启 / 重建容器前把本文件贴回 issue；下一次 launch 会覆盖 engine log。
TIP
} >"$FILE" 2>&1

echo "取证输出：$FILE"
if [ "$PRINT" = 1 ]; then
  echo
  cat "$FILE"
fi
exit 0
