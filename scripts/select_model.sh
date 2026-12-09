#!/usr/bin/env bash
# 切换模型：改写 .env 里的 FAMILY / MODEL / PRESET，再重建容器。
#
#   pixi run model-flash     # Qwen3.8-Flash-Next（默认）
#   pixi run model-35b       # Qwen4-35B-A3B（Unsloth GGUF，需 Strata 0.2.26+ 镜像，当前 0.2.27）
#   pixi run model-inkling   # Inkling 2 Mini（12G 卡 100% 显存）
#
# 所有模型共用一个 Strata 服务和一个数据目录；切换只是换容器启动参数，
# 已下载的权重和各自的 preset 都留着，切回来不会重新下载。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

# 各档位的常用上下文；切换时只在当前值还是模板默认 / 别的档位常用值时改写
ALL_CTX_HINTS="128k 32k"

case "${1:-}" in
  flash)
    FAMILY=qwen
    MODEL=IQ2_XS
    PRESET=flash-next
    CTX_HINT=128k
    LABEL="Qwen3.8-Flash-Next（qwen / IQ2_XS）"
    NOTE="下载约 68 GB，内存建议 64 GiB"
    ;;
  35b)
    FAMILY=qwen4-35b-a3b
    MODEL=UD-Q4_K_XL
    PRESET=qwen4-35b-a3b
    CTX_HINT=128k
    LABEL="Qwen4-35B-A3B（qwen4-35b-a3b / UD-Q4_K_XL）"
    NOTE="下载约 37 GB（另需约 27 GB 本地准备），内存 64 GiB 推荐；上下文默认 128k（KV 只在 10 个 full-attention 层，约 2–3 GB 内存），内存紧张再改 32k/64k；需 Strata 0.2.26+ 镜像（0.2.27 已带 strata-q4-lite）"
    ;;
  inkling)
    FAMILY=inkling-2-mini
    MODEL=SQ-10
    PRESET=inkling-2-mini
    CTX_HINT=32k
    LABEL="Inkling 2 Mini（inkling-2-mini / SQ-10）"
    NOTE="下载约 10.5 GB，12G 卡 32K 可用（冷专家自动放内存/SSD），内存 16 GiB 起；魔搭 / HuggingFace 均可"
    ;;
  *)
    echo "用法：$0 flash|35b|inkling（35b = Qwen4-35B-A3B）" >&2
    exit 2
    ;;
esac

if [ ! -f .env ]; then
  echo "没有 .env，先从 .env.example 复制一份"
  cp .env.example .env
fi

# Qwen4-35B-A3B 要 Strata 0.2.26 起的 strata-q4-lite 引擎（0.1.74）。镜像不够新就先拒绝：
# 只写好 .env 再 force-recreate，会把正在跑的服务换成一个起不了这个家族的容器。
if [ "$FAMILY" = "qwen4-35b-a3b" ]; then
  image="$(grep '^STRATA_IMAGE=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)"
  image="${image:-ghcr.io/niko1221/strata:0.2.27-cuda13}"
  tag="${image##*:}"
  minor="$(printf '%s' "$tag" | sed -n 's/^0\.2\.\([0-9][0-9]*\).*/\1/p')"
  if [ -z "$minor" ]; then
    # latest-cuda13 / 不带 tag：解析不出版本就按拒绝处理，别赌它指向的就是够新的版本
    echo "拒绝切换：无法从 STRATA_IMAGE=$image 读出 0.2.x 版本号，Qwen4-35B-A3B 需要 Strata 0.2.26+（strata-q4-lite 引擎 0.1.74）。" >&2
    echo "latest-cuda13 和不带 tag 的写法脚本不替你判断；请显式写 ...:0.2.27-cuda13（或更高）再执行本命令。" >&2
    echo ".env 未改动，正在跑的服务不受影响。" >&2
    exit 2
  fi
  if [ "$minor" -lt 26 ]; then
    echo "拒绝切换：Qwen4-35B-A3B 需要 Strata 0.2.26+ 镜像（strata-q4-lite 引擎 0.1.74），当前 STRATA_IMAGE=$tag。" >&2
    echo "0.2.24 及更早的镜像没有这个引擎，重建容器会让服务起不来；.env 未改动，正在跑的服务不受影响。" >&2
    echo "先在 .env 里改成 STRATA_IMAGE=ghcr.io/niko1221/strata:0.2.27-cuda13（见 docs/models.md），再执行本命令。" >&2
    exit 2
  fi
fi

set_env() {
  local key="$1" value="$2"
  if grep -q "^${key}=" .env; then
    sed -i "s|^${key}=.*|${key}=${value}|" .env
  else
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

set_env STRATA_FAMILY "$FAMILY"
set_env STRATA_MODEL "$MODEL"
set_env STRATA_PRESET "$PRESET"

# 上下文只在没设置时给默认值；仍是模板默认值或别的档位常用值时按模型改写，避免大上下文在 12G 卡上直接 OOM
is_ctx_hint() {
  # 35B 的 32k 是文档给出的省内存档：用户手动设了就保留，别当「别的档位常用值」改回去
  if [ "$FAMILY" = "qwen4-35b-a3b" ] && [ "$1" = "32k" ]; then
    return 1
  fi
  case " $ALL_CTX_HINTS " in *" $1 "*) return 0 ;; esac
  return 1
}
template_ctx="$(grep '^STRATA_CONTEXT=' .env.example | cut -d= -f2-)"
if ! grep -q '^STRATA_CONTEXT=.\+' .env; then
  set_env STRATA_CONTEXT "$CTX_HINT"
  echo "上下文未设置，按 $MODEL 的常用值写入 STRATA_CONTEXT=$CTX_HINT（内存紧张可调小）"
else
  cur_ctx="$(grep '^STRATA_CONTEXT=' .env | cut -d= -f2-)"
  if { [ "$cur_ctx" = "$template_ctx" ] || is_ctx_hint "$cur_ctx"; } && [ "$cur_ctx" != "$CTX_HINT" ]; then
    set_env STRATA_CONTEXT "$CTX_HINT"
    echo "上下文还是默认值或别的档位常用值 $cur_ctx，按 $MODEL 改写为 STRATA_CONTEXT=$CTX_HINT（内存紧张可调小）"
  elif [ "$cur_ctx" != "$CTX_HINT" ]; then
    echo "注意：当前 STRATA_CONTEXT=$cur_ctx，$MODEL 的常用值是 $CTX_HINT；保留当前值不动（内存紧张就用小档）"
  fi
fi

echo "切到 $LABEL"
echo "  STRATA_FAMILY=$FAMILY  STRATA_MODEL=$MODEL  STRATA_PRESET=$PRESET"
echo "  $NOTE"

if ! docker info >/dev/null 2>&1; then
  echo
  echo "docker daemon 不可达，只改好了 .env；能起容器时执行：pixi run recreate" >&2
  exit 0
fi

echo "重建容器（会先卸载旧模型；首次加载新模型需要下载权重）..."
docker compose up -d --force-recreate
echo
echo "看进度：pixi run logs      自检：pixi run smoke"
