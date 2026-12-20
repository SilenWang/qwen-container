#!/usr/bin/env bash
# 切换模型：改写 .env 里的 FAMILY / MODEL / PRESET（以及该档位的上下文 / 并发 / KV），再重建容器。
#
#   pixi run model-flash     # Qwen3.8-Flash-Next（默认）
#   pixi run model-35b       # Qwen4-35B-A3B（Unsloth GGUF，需 Strata 0.2.26+ 镜像，当前 0.2.34）
#   pixi run model-inkling   # Inkling 2 Mini（12G 卡 SQ-10 32K）
#
# 所有模型共用一个 Strata 服务和一个数据目录；切换只是换容器启动参数，
# 已下载的权重和各自的 preset 都留着，切回来不会重新下载。
#
# 并发 / KV 是模型相关的，跟着档位一起写：
#   35b     4 路 × 128K，KV q4_0，KV 驻留 16384（总分 KV 预算与 2 路 × 256K 相同）
#   flash   CONTEXT=128k，并发按显卡自动，KV int8
#   inkling CONTEXT=32k，并发按显卡自动（12G 卡即 1），KV int8
# 只在当前值还是模板默认值 / 别的档位写过的值时改写，手调过的值一律保留。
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
    KV_HINT=int8           # Flash-Next 的 KV 走默认 int8；q4_0 会掉长文精度，不跟着 35B 写
    PARALLEL_HINT=         # 按显卡自动（12G 卡一般是 1 路）
    KV_RESIDENT_HINT=      # 不传 --kv-resident，整段 KV 放显存
    LABEL="Qwen3.8-Flash-Next（qwen / IQ2_XS）"
    NOTE="下载约 68 GB，内存建议 64 GiB"
    ;;
  35b)
    FAMILY=qwen4-35b-a3b
    MODEL=UD-Q4_K_XL
    PRESET=qwen4-35b-a3b
    CTX_HINT=128k
    KV_HINT=q4_0           # 5,760 B/token：128K 每槽约 0.70 GiB 锁页内存
    PARALLEL_HINT=4        # 4 个 slot：总分 KV 预算与 2 路 × 256K 相同；总吞吐↑、每路↓、不用排队
    KV_RESIDENT_HINT=16384 # 留 16K cell 在显存，其余流式，别把 expert cache 挤掉
    LABEL="Qwen4-35B-A3B（qwen4-35b-a3b / UD-Q4_K_XL）"
    NOTE="下载约 37 GB（另需约 27 GB 本地准备），内存 64 GiB 推荐；默认 4 路 × 128K（q4_0 KV + kv-resident 16384：聚合吞吐上升、不用排队，代价是每路变慢；官方 12G 参考单请求 -11~24%），需要单路最快就把 STRATA_PARALLEL 改成 1；需 Strata 0.2.26+ 镜像（0.2.34 里 Qwen4 走主引擎 0.1.84）"
    ;;
  inkling)
    FAMILY=inkling-2-mini
    MODEL=SQ-10
    PRESET=inkling-2-mini
    CTX_HINT=32k
    KV_HINT=int8           # Inkling 引擎只收 fp16 / fp8 / k8v8 / k8v4，q4_0 会被拒
    PARALLEL_HINT=         # 按显卡自动（12G 卡即 1 路）
    KV_RESIDENT_HINT=      # Inkling 有自己的 KV 卸载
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

# Qwen4-35B-A3B 要 Strata 0.2.26 起的引擎（0.2.26 起是 strata-q4-lite 0.1.74，0.2.30 起装不下可选主引擎，0.2.32 起改走主引擎）。
# 镜像不够新就先拒绝：
# 只写好 .env 再 force-recreate，会把正在跑的服务换成一个起不了这个家族的容器。
if [ "$FAMILY" = "qwen4-35b-a3b" ]; then
  image="$(grep '^STRATA_IMAGE=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)"
  image="${image:-ghcr.io/niko1221/strata:0.2.34-cuda13}"
  tag="${image##*:}"
  minor="$(printf '%s' "$tag" | sed -n 's/^0\.2\.\([0-9][0-9]*\).*/\1/p')"
  if [ -z "$minor" ]; then
    # latest-cuda13 / 不带 tag：解析不出版本就按拒绝处理，别赌它指向的就是够新的版本
    echo "拒绝切换：无法从 STRATA_IMAGE=$image 读出 0.2.x 版本号，Qwen4-35B-A3B 需要 Strata 0.2.26+ 镜像。" >&2
    echo "latest-cuda13 和不带 tag 的写法脚本不替你判断；请显式写 ...:0.2.34-cuda13（或更高）再执行本命令。" >&2
    echo ".env 未改动，正在跑的服务不受影响。" >&2
    exit 2
  fi
  if [ "$minor" -lt 26 ]; then
    echo "拒绝切换：Qwen4-35B-A3B 需要 Strata 0.2.26+ 镜像，当前 STRATA_IMAGE=$tag。" >&2
    echo "0.2.24 及更早的镜像跑不了这个家族，重建容器会让服务起不来；.env 未改动，正在跑的服务不受影响。" >&2
    echo "先在 .env 里改成 STRATA_IMAGE=ghcr.io/niko1221/strata:0.2.34-cuda13（见 docs/models.md），再执行本命令。" >&2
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

# 并发 / KV / KV 驻留：同样是「只在还是默认值时改写」。空值也算模板默认值
# （STRATA_PARALLEL 留空 = 按显卡自动），别的档位写过的那几个值也算默认；
# 其余（用户手调的 1 / 2 / 8、int8、开关过的 kv-resident）一律保留。
get_env() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true; }
template_value() { grep -E "^$1=" .env.example 2>/dev/null | tail -1 | cut -d= -f2- || true; }
set_if_default() {
  local key="$1" want="$2" hints="${3:-}" cur tpl
  cur="$(get_env "$key")"
  tpl="$(template_value "$key")"
  if [ -n "$cur" ] && [ "$cur" != "$tpl" ]; then
    case " $hints " in
      *" $cur "*) ;;
      *) echo "注意：$key=$cur 是你自己设的，保留不动" ; return 0 ;;
    esac
  fi
  if [ "$cur" = "$want" ]; then return 0; fi
  set_env "$key" "$want"
  echo "按 $MODEL 写入 $key=${want:-（留空）}"
}

# hints 列出别的档位会写进去的值，用来判断「这个值是不是上一个档位留下的」
set_if_default STRATA_KV          "$KV_HINT"          "int8 q4_0"
set_if_default STRATA_PARALLEL    "$PARALLEL_HINT"    "1 4"
set_if_default STRATA_KV_RESIDENT "$KV_RESIDENT_HINT" "16384"

echo "切到 $LABEL"
echo "  STRATA_FAMILY=$FAMILY  STRATA_MODEL=$MODEL  STRATA_PRESET=$PRESET"
echo "  $NOTE"
echo "  上下文 / 并发：$(get_env STRATA_CONTEXT) / $(get_env STRATA_PARALLEL) 路   KV=$(get_env STRATA_KV)   KV 驻留=$(get_env STRATA_KV_RESIDENT)"

if ! docker info >/dev/null 2>&1; then
  echo
  echo "docker daemon 不可达，只改好了 .env；能起容器时执行：pixi run recreate" >&2
  exit 0
fi

echo "重建容器（会先卸载旧模型；首次加载新模型需要下载权重）..."
docker compose up -d --force-recreate
echo
echo "看进度：pixi run logs      自检：pixi run smoke"
