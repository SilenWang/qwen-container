# Strata 服务

服务名 `strata`，容器名 `qwen-strata`，默认端口 `127.0.0.1:8080`。一个服务里跑一个模型：
用 `STRATA_FAMILY` / `STRATA_MODEL` 选哪一个（各档位见 [README](../README.md) 和 [models.md](models.md)）。

## 关键运行参数

全部在 `.env`，改完要 `pixi run recreate` 才生效。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `STRATA_FAMILY` | `qwen` | `qwen` = Flash-Next 的 ISTA-DASLab 原版分档；`qwen4-35b-a3b` = Qwen4-35B-A3B；`inkling-2-mini` = Inkling 2 Mini；另有 `unsloth` / `coder` / `swift` 等 |
| `STRATA_MODEL` | `IQ2_XS` | 档位名；Flash-Next 用 `Q2_0` / `IQ2_XS` / `IQ3_XXS` / `IQ3_S`，Qwen4-35B-A3B 的 Unsloth GGUF 用 `UD-Q4_K_XL` / `UD-IQ4_XS` / `UD-IQ3_XXS`、`.strata` 用 `Compact` / `Balanced` / `Ultra`，Inkling 用 `SQ-10` / `SQ-15` / `SQ-20`；留空由 Strata 按显卡自选 |
| `STRATA_PRESET` | `flash-next` | Strata 在数据目录里保存运行参数的槽位名；每个模型各用一个，切换不会互相覆盖 |
| `STRATA_IMAGE` | `ghcr.io/niko1221/strata:0.2.34-cuda13` | cuda13 要驱动 580+；GTX 10 / P100 / V100 或驱动 575–579 用 `cuda12`。0.2.21 起镜像自带 `strata-inkling`（0.2.34 里是 0.1.83；四级 MoE：显存不足时冷专家自动放内存/SSD）。**Qwen4-35B-A3B 要 0.2.26+**：0.2.26 起用 `strata-q4-lite`（0.1.74），0.2.30 起装不下时可选主引擎，0.2.32 起 NVIDIA 全面改走主引擎（0.2.34 里是 0.1.84，镜像内已无该程序），见 [models.md](models.md) |
| `STRATA_CONTEXT` | `128k` | 32k / 64k / 128k / 256k，或直接写 token 数；**这是每个 slot 的上下文**（`--max-context`，不被 `--parallel` 等分）。Qwen4-35B-A3B 默认 128k（模型可到 1M；内存紧张改 64k / 32k，脚本会保留你设的值），Inkling 常用 32k（可到 256k） |
| `STRATA_KV` | `int8` | 会话 KV 格式；`q4_0` 省一半内存（每 token 5,760 B）。Qwen4 的 4 路默认 `q4_0`（`pixi run model-35b` 写入）；Inkling 引擎只收 fp16 / fp8 / k8v8 / k8v4，切过去会写回 `int8` |
| `STRATA_KV_RESIDENT` | 空 | 引擎 `--kv-resident N`：每层留在显存的 KV cell 数，其余流式放锁页内存；空 = 不传（引擎默认 0，整段 KV 进显存）。compose 会把它拼进 `STRATA_SET`。Qwen4 的 4 路默认 `16384` |
| `STRATA_VISION` | `off` | 图片输入；`on` 会多下约 0.9 GB 的读取器（12G 卡上跑 CPU） |
| `STRATA_TUNE` | `skip` | `quick` 首启做一次硬件校准（5–20 分钟，只做一次） |
| `STRATA_PARALLEL` | 空 | 并发数 1–8；空 = 按显卡自动（12/16G 单卡一般是 1）。引擎收到的是 `--parallel N`，单卡上等价 `--batch N`：N 个 slot 各有自己的会话态。Qwen4 的 4 路默认 `4`（`pixi run model-35b` 写入） |
| `STRATA_RAM_KEEP_GIB` | `0` | 给系统留出的空闲内存（GiB）；跑大档位或机器还要干别的时设 6–8 |
| `STRATA_IDLE_UNLOAD_S` | `1800` | 空闲释放：多少秒没有新请求就卸载模型（0 = 关闭）；由 `idle-unload` 辅助容器执行 |
| `STRATA_IDLE_POLL_S` | `60` | 空闲检查间隔（秒）；阈值误差不超过这个值 |
| `STRATA_UNLOAD_WAIT_S` | `45` | `POST /unload?wait=N`：服务端先等正在跑的请求收尾，最多 N 秒 |
| `STRATA_UNLOAD_TIMEOUT_S` | `90` | 卸载控制请求的客户端超时；必须大于 `STRATA_UNLOAD_WAIT_S`，也要覆盖 Strata 结束引擎的最坏 45s |
| `STRATA_SET` | 空 | 高级引擎参数，空格分隔 `KEY=VALUE`（等价于 `strata launch --set`） |
| `STRATA_SOURCE` | 空 | 模型下载源：空 = HuggingFace，`modelscope` = 魔搭（国内）。**只作用于 Flash-Next（`qwen` 家族）** |
| `HF_ENDPOINT` | 空 | HuggingFace 镜像站，如 `https://hf-mirror.com`。**只作用于 Flash-Next（`qwen` 家族）** |
| `STRATA_INKLING_SOURCE` | 空 | Inkling 2 Mini 的下载 base（完整 URL）；空 = `https://huggingface.co/strata-engine/Inkling-2-Mini-Strata/resolve/main`。魔搭的 base 见[国内网络](#国内网络modelscope-或-hf-镜像) |
| `STRATA_API_KEY` | 空 | 16 字符以上；空 = 首启自动生成并存进数据目录 |
| `STRATA_DATA_DIR` | `./strata-data` | 宿主机数据目录（挂到容器 `/data`）；已下好模型时指过去可避免重复下载 |
| `STRATA_MODEL_HOST_DIR` | `./models` | 已经有一份 GGUF 分片目录时，宿主机上的目录（挂到容器 `/models`） |
| `STRATA_MODEL_PATH` | 空 | 容器内的分片目录（通常 `/models`）；留空 = 让 Strata 自己下载 |
| `STRATA_BIND_ADDR` / `STRATA_PORT` | `127.0.0.1` / `8080` | 只绑本机；对外暴露时务必换成自己设的 key |

## 并发与上下文怎么算

`STRATA_PARALLEL` 和 `STRATA_CONTEXT` 在引擎里是两个独立参数：`--parallel N` 给 N 个 slot，
`--max-context` 是**每个 slot** 的上下文 —— llama.cpp 那种「`-c` 被 `-np` 等分」在这里不成立：

| 配置 | slot 数 | 每槽 `n_ctx` | 总 KV 预算 |
|---|---:|---:|---|
| `PARALLEL=`（自动）+ `CONTEXT=256k` | 1 | 262144 | 262144 cell |
| `PARALLEL=2` + `CONTEXT=256k` | 2 | 262144 | 524288 cell |
| `PARALLEL=4` + `CONTEXT=128k` | 4 | 131072 | 524288 cell（同上一行） |

同样的 KV 预算下，多出来的 slot 只多占一点会话态。并发换来的是**聚合吞吐上升 + 不用排队**，
代价是**每路变慢**：slot 的显存本来可以装专家，而且 batch 窗口每层要读更多 CPU 专家。本机
（RTX 3060 12G / `UD-Q4_K_XL`）同 prompt 预热后实测：单路 63–68 tok/s，2 路聚合 92–94（每路 46–48），
4 路聚合 131–132（每路 33–34）——总吞吐差不多翻倍，单请求速度约 -50%；官方 12G 表同向
（N=2 106 → N=4 122），并写明单请求慢 11–24%。`pixi run model-35b` 写的默认就是 4 路 × 128K，验证：

```bash
pixi run slots      # 应见 4 个 slot，每槽 n_ctx=131072
```

`--kv-resident N`（`STRATA_KV_RESIDENT`）把每槽的 KV 留在显存的只有 N 个 cell，其余流式放进
锁页内存；不设时整段 KV 进显存，4 路 × 128K 会把专家缓存挤掉。模型被空闲释放后 `/slots`
返回空数组（正常），先 `pixi run smoke` 发一次请求再查。

## 模型从哪下载

不用手动下：容器首启时由 Strata 自己下载到数据目录（默认 `./strata-data/`）：

| 家族 | 内容 | 来源 | 体积 |
|---|---|---|---:|
| Flash-Next | GGUF 分片（按档位选） | `ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF` 的 `IQ2_XS/` 等子目录 | 66–84 GB |
| Qwen4-35B-A3B（GGUF） | GGUF 两分片 + `mmproj` | `unsloth/Qwen4-35B-A3B-GGUF` | 约 37 GB（另加约 27 GB 本地准备） |
| Qwen4-35B-A3B（`.strata`） | `.strata` 档位 + PLE 表 | `strata-engine/Qwen4-35B-A3B-Strata` | 23–40 GB |
| Inkling 2 Mini | `.strata` 包（按档位选） | `strata-engine/Inkling-2-Mini-Strata` | 10.5–19.4 GB |

Flash-Next 另会在本地生成预处理包 / 草稿层（`packs/`，约 2 GB）；草稿层默认用 **DFlash2**（约 0.8 GB），
**不会**下 MTP 那 6 GB，只有显式 `--drafting mtp` 才会去取 MTP 张量。

Qwen4-35B-A3B 的 Unsloth GGUF 会在首次安装时生成 40 层 trunk view、专家 pack 和 MTP 草稿层（约 27 GB，
不含在上面 37 GB 的下载里）；`.strata` 三档则另下 11.5 GB 的 PLE n-gram 表。

Inkling 2 Mini 是 Strata 自己的 `.strata` 打包格式，不再生成预处理包：自带 DSpark 草稿层，
开图另下 `Inkling-2-Mini-Vision.strata`（0.64 GB）。

### 国内网络：ModelScope 或 HF 镜像

Flash-Next 两选一，都写在 `.env` 里，改完 `pixi run recreate`（Qwen4-35B-A3B 走 Unsloth 的
HuggingFace 仓库，不受这两个变量控制）：

- **魔搭 ModelScope**（推荐）：同名仓库、同路径，Strata 原生支持 —— `STRATA_SOURCE=modelscope`。
  Flash-Next 在 `https://www.modelscope.cn/models/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF`
  上 `IQ2_XS/` 两个分片都在（39.2 + 28.8 GB）。ModelScope 提供的是仓库当前文件，下载后会按它公布的 SHA-256 校验。
- **HF 镜像站**：`HF_ENDPOINT=https://hf-mirror.com`（仍按 pinned revision 下载并校验）。

**Inkling 2 Mini 也能走魔搭**：`strata-engine/Inkling-2-Mini-Strata` 在魔搭已有同名仓库
（2026-11-23 建仓，`SHA256SUMS.txt` 与 HuggingFace 一致）。它不受 `STRATA_SOURCE` / `HF_ENDPOINT` 控制，
要单独指一个 base：

```bash
# .env —— 魔搭（国内推荐；注意分支是 resolve/master，不是 main）
STRATA_INKLING_SOURCE=https://www.modelscope.cn/models/strata-engine/Inkling-2-Mini-Strata/resolve/master

# 或 HuggingFace 镜像站
# STRATA_INKLING_SOURCE=https://hf-mirror.com/strata-engine/Inkling-2-Mini-Strata/resolve/main
```

不写这个变量就从官方 `huggingface.co` 取（`strata-engine/.../resolve/main`）。下载支持断点续传；
已下好的文件不会因为换源重下，但换档位会另下。

### 复用已经下载好的模型

把 `STRATA_DATA_DIR` 指向那份数据目录即可：

```bash
# .env
STRATA_DATA_DIR=/mnt/raid/llm_models
```

目录里应是 Strata 自己的布局（Qwen：`Strata-data/models/<档位>/…gguf`；Inkling：
`Strata-data/models/inkling-2-mini/…strata`；另有 `Strata-data/packs/…`），这样 `pixi run up` 直接加载、不再下载。

也可以只挂一份模型目录（直接放在这个目录里，不是再套一层子目录）。Qwen 是 GGUF 分片，
Inkling 是 `.strata` 包：

```bash
# .env
STRATA_MODEL_HOST_DIR=/srv/gguf/IQ2_XS    # 宿主机目录，挂到容器的 /models（只读）
STRATA_MODEL_PATH=/models                 # 容器内路径
STRATA_MODEL=IQ2_XS                       # 和数据目录 / 分片对应的档位
```

`docker-compose.yml` 已经透传 `MODEL_PATH`，改完 `.env` 直接 `pixi run recreate`。
`STRATA_MODEL_PATH` 不设而只设 `STRATA_MODEL_HOST_DIR` 的话，Strata 会忽略挂进来的目录、照常下载。

确认会不会被重新下载：

```bash
pixi run preflight
# 已下载 IQ2_XS：2 个分片，66G → 启动时不会再下载
# 或：数据目录里还没有模型分片 → 首次启动会下载 IQ2_XS
```

## 不用 compose，直接 docker run

```bash
docker run -d --name qwen-strata --gpus all \
  -p 127.0.0.1:8080:8080 \
  --ulimit memlock=-1:-1 --shm-size 2g --stop-timeout 120 \
  -v /mnt/raid/llm_models:/data \
  -e FAMILY=qwen4-35b-a3b -e MODEL=UD-Q4_K_XL -e PRESET=qwen4-35b-a3b \
  -e CONTEXT=128k -e KV=q4_0 -e PARALLEL=4 -e STRATA_SET="kv-resident=16384" \
  ghcr.io/niko1221/strata:0.2.34-cuda13
```

> 这个例子用的是 Qwen4 档位，需要 0.2.26+ 镜像；本仓库钉的是 `0.2.34-cuda13`（0.2.26 起走
> `strata-q4-lite` 0.1.74，0.2.30 起装不下可选主引擎，0.2.32 起 NVIDIA 全面改走主引擎 0.1.84）。
> `0.2.24` 及更早的镜像跑不了 Qwen4（Flash-Next / Inkling 用哪个 tag 都能跑）。
> 例子里的 `PARALLEL=4` + `CONTEXT=128k` + `KV=q4_0` + `STRATA_SET="kv-resident=16384"`
> 就是 12G 卡上 4 路 × 128K 的默认组合（见 [models.md](models.md)）；只要单路最快就去掉
> `PARALLEL` 和 `STRATA_SET`，并把 `KV` 换回 `int8`。

Inkling 2 Mini 用 `FAMILY=inkling-2-mini MODEL=SQ-10 PRESET=inkling-2-mini`（12G 卡 32K 可用，冷专家自动落内存/SSD；需要 0.2.21+ 镜像，0.2.34 里该引擎是 0.1.83）。

`MODEL` 必须和数据目录里已下载的档位一致。不传 `API_KEY` 时会自动生成并存在 `/data/state/api-key`，
用 `docker exec qwen-strata strata launch --show-key --preset qwen4-35b-a3b` 查看。

## 注意事项

- **key 要等服务跑起来**：首启下载 / 加载期间还没有 key，`pixi run key` 会报 “There is no API key for that launch”；
  等 `pixi run ps` 显示 `healthy` 再取。想固定 key 就在 `.env` 设 `STRATA_API_KEY`（16 字符以上），首启就会用它。
- **等服务的超时**：`pixi run smoke` / `pixi run longctx` 默认等 1 小时（`STRATA_READY_TIMEOUT` 秒）；
  首启下载更久就 `STRATA_READY_TIMEOUT=21600 pixi run smoke`。
- **首次启动会下载模型**（Flash-Next 66–84 GB / Qwen4-35B-A3B 约 37 GB / Inkling 10.5–19.4 GB）
  + 预处理包/草稿层，到数据目录。
  这期间 `docker ps` 显示 `starting`（不是 unhealthy），进度看 `pixi run logs`。
  下载可断点续传，中断后重新 `pixi run up` 会接着下。磁盘建议 SSD/NVMe —— 专家权重会按需从盘上读。
- **模型在宿主机，不在容器里**：数据目录以 bind mount 挂到容器的 `/data`，删容器 / 换镜像都不丢权重。
  所有模型的文件和平共处，切换不会删掉另一个。
- **单卡只能跑一个模型**：切换模型会重建容器，旧模型的显存随之释放；不需要手动停两个服务。
- **内存不够时会自动降级**：Strata 改成从 SSD 读专家（low-RAM 模式），能跑但明显变慢；
  32 GiB 内存跑 Flash-Next 建议直接用 `coder` 档。
- **首次加载慢**：要往内存里装几十 GB，1–3 分钟内机器可能很卡，属正常。
- **长上下文的第一轮很慢**（prefill 是瓶颈），后续轮次只读增量，几秒内开始。
- **换 `.env` 后要 `pixi run recreate`**；`pixi run restart` 不会重新读配置。
- **镜像升级**：`pixi run pull && pixi run recreate`，模型和 preset 保留在数据目录。
- **空闲释放**：默认 30 分钟没有新请求就卸载模型（`STRATA_IDLE_UNLOAD_S`，0 = 关闭），
  由 `idle-unload` 辅助容器调用 `POST /unload?wait=45`；下一次请求会自动加载。
  日志看 `pixi run idle-logs`。卸载 → 下一次请求 → 重新加载这条链路用 `pixi run reload-check` 验，
  它只发一次请求、失败时打印 503 响应体 / engine log / GPU 设备状态，不重试。
