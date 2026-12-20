# 模型与档位

一个 Strata 服务，三套模型参数（切换方式见 [README](../README.md)）。这一页写各模型是什么、
需要多少资源、档位之间差多少。

## Qwen3.8-Flash-Next

| 项目 | 值 |
|---|---|
| 模型 | `Qwen3.8-Flash-Next`（MoE，每层 512 专家 / 每 token 激活约 10 个，带 MTP 投机解码头） |
| 权重来源 | `ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF`（首启自动下载并准备） |
| 启动参数 | `STRATA_FAMILY=qwen` + `STRATA_MODEL=IQ2_XS` |
| 分档 | `Q2_0` / `IQ2_XS` / `IQ3_XXS` / `IQ3_S`，默认 `IQ2_XS`；32 GiB 内存机器用 `coder` 档（`IQ1_M`） |
| 最大上下文 | 128K（`STRATA_CONTEXT=128k`，可到 256K） |
| 显存 / 内存 | 12 GB 显存 + `IQ2_XS` 约需 46 GiB 内存（建议 64 GiB） |
| 磁盘 | 66–84 GB 权重 + 约 2 GB 预处理包/草稿层 + 镜像 2.2 GB，建议 NVMe |

### 档位与资源

「启动需内存」≈ 首启要放进内存的专家 + 10 GB 系统余量（数字来自 Strata 文档）。

| 档位 | 权重（内存+显存） | 启动需内存 | 下载 | 评测均分 | 特点 |
|---|---:|---:|---:|---:|---|
| `Q2_0` | 37.6 GB | 44 GB | 66 GB | 89.07 | 最快，质量够用 |
| `IQ2_XS` | 39.2 GB | 46 GB | 68 GB | 89.16 | 默认：速度和质量的平衡点 |
| `IQ3_XXS` | 47.0 GB | 53 GB | 76 GB | 92.57 | 更慢，质量更好 |
| `IQ3_S` | 54.8 GB | 60 GB | 84 GB | 93.26 | 最慢，质量最好 |
| `coder`（`IQ1_M`） | — | 33 GB | — | — | 砍掉一半专家，偏代码；32 GiB 内存机器用这档 |

「评测均分」= AIME25 / GPQA-Diamond / LiveCodeBench v6 三项平均，取自 ISTA-DASLab 模型卡
（BF16 同口径 93.12）。四档在 zero-shot 五任务（arc/hellaswag/winogrande/piqa）上都与 BF16 持平（77–78），
差距主要出现在推理和代码生成上。`IQ2_XS → IQ3_S` 是 +4.1 分（GPQA-D +5.6、LCB v6 +3.4、AIME25 +3.3），
代价是 decode 约慢一倍。

### 12G 显卡能选到哪一档

显存不是门槛（Strata 最低要求就是 12 GB 卡），内存才是。3060 12G + 64 GB 实测跑过 `IQ3_S`，
128K / 260K 上下文召回都正常，decode 约 19–20 tok/s、32K prompt prefill 约 820 tok/s（128K 首轮约 160 s）；
官方另有一组 63 GB 机器上 128K 跑到 25–28 tok/s 的记录（内存装不下全部专家时，引擎会自动走
「内存副本 + 按需读盘」）。

选择建议：

- 64 GiB 内存、更在意质量 → `IQ3_S`
- 48 GiB 内存 → `IQ3_XXS`（约 26–27 tok/s）
- 32 GiB 内存 → `IQ2_XS`，或 coder 档
- 只想要速度 → `Q2_0` 或 `IQ2_XS`（3060 上 decode 约 40–46 tok/s）

### 实测参考

社区实测（RTX 3060 12G + i7-12700 + 64 GB，`IQ2_XS`，128K 上下文，Windows v0.1.41）：decode 约
40–46 tok/s，32K prompt 约 930 tok/s（128K 首次 prefill 约 2 分钟），上下文召回正常。

> 这些数字是参考值；实际速度取决于显卡、内存带宽、CPU 和磁盘，本项目不承诺具体数值。

## Qwen4-35B-A3B

| 项目 | 值 |
|---|---|
| 模型 | `Qwen4-35B-A3B`（MoE：35B 总参 / 每 token 激活约 3B，40 层、256 专家 / top-8；每 4 层 1 个 full-attention、中间 3 个 GDN 层） |
| 权重来源 | Unsloth `unsloth/Qwen4-35B-A3B-GGUF`（默认 `UD-Q4_K_XL`，两个分片 + `mmproj-BF16.gguf`）；Strata 自己的 `.strata` 三档来自 `strata-engine/Qwen4-35B-A3B-Strata` |
| 启动参数 | `STRATA_FAMILY=qwen4-35b-a3b` + `STRATA_MODEL=UD-Q4_K_XL` |
| 分档 | Unsloth GGUF：`UD-Q4_K_XL`（默认）/ `UD-IQ4_XS` / `UD-IQ3_XXS`；Strata `.strata`：`Compact` / `Balanced` / `Ultra` |
| 上下文 | 每槽默认 128K（4 路 × 128K，见下面「12G 卡默认：4 路 × 128K」）；Unsloth GGUF 最长 1M，`.strata` 三档最长 512K（0.2.26）；12G 卡 + 64 GiB 内存可直接用 128K |
| 并发 | `STRATA_PARALLEL=4`（`--parallel 4`，单卡上即引擎的 `--batch 4`）；单路最快就改成空 / 1 |
| 显存 / 内存 | `UD-Q4_K_XL` 主干整份约 22 GiB 显存；12G 卡装不下的专家落内存/SSD，内存推荐 64 GiB |
| 磁盘 | 下载约 37 GB（两分片 24.7 + 11.5 GB，加 `mmproj` 0.9 GB）+ 首次安装的 trunk view / pack / 草稿层约 27 GB |

| 档位 | 主干大小 | 说明 |
|---|---:|---|
| `UD-Q4_K_XL` | 24.7 GB + PLE 表 11.5 GB | 默认；Unsloth Dynamic 4-bit，12G 卡靠 `expert-cache auto` 把专家放内存 |
| `UD-IQ4_XS` | 20.5 GB + PLE 表 11.5 GB | 更小更快，24G 卡可整份进显存 |
| `UD-IQ3_XXS` | 17.2 GB + PLE 表 11.5 GB | 最小的量化，面向 12–16G 卡 |
| `Compact` | 11.49 GB + PLE 表 11.52 GB | Strata `.strata` 档，12–16G 卡 |
| `Balanced` | 22.64 GB + PLE 表 11.52 GB | Strata `.strata` 档，24G 卡 |
| `Ultra` | 28.08 GB + PLE 表 11.52 GB | Strata `.strata` 档，32G 以上 |

### 12G 卡默认：4 路 × 128K

`pixi run model-35b` 写的默认值就是 12G 单卡能给的「4 路 + 128K 上下文」组合：

```dotenv
STRATA_CONTEXT=128k      # 每槽 131072（引擎 --max-context 131072，不被 --parallel 等分）
STRATA_PARALLEL=4        # 引擎 --parallel 4，单卡上即 --batch 4
STRATA_KV=q4_0           # 5,760 B/token
STRATA_KV_RESIDENT=16384 # 引擎 --kv-resident 16384：每槽 16K cell 的 KV 留显存，其余流式
```

**账本**（q4_0 = 5,760 B/token）：

| 项目 | 2 路 × 256K（旧默认） | 4 路 × 128K（现在） |
|---|---:|---:|
| 每槽锁页内存（KV 流式） | 262144 × 5,760 B ≈ 1.41 GiB | 131072 × 5,760 B ≈ **0.70 GiB** |
| 4/2 槽合计 | 2.81 GiB | 2.81 GiB（**不变**） |
| slot 会话 VRAM | 约 0.54 GiB × 2 | 略小 × 4（多两个 slot 的固定开销） |

也就是把原来给 2 路 256K 的 KV 预算平摊给 4 路 128K，显存只多两个 slot 的小额固定开销。

**本机实测**（RTX 3060 12G，`UD-Q4_K_XL`，镜像 `0.2.34-cuda13` / 引擎 0.1.84，34 tok prompt、
每路 128 output tokens、关思考、temperature 0、**预热后**、每档 2 轮取范围）：

| 并发 | 墙钟 | 聚合吞吐 | 每路 |
|---|---:|---:|---:|
| 1 路 | 1.90–2.04 s | 63–68 tok/s | 63–68 tok/s |
| 2 路 | 2.73–2.79 s | 92–94 tok/s | 46–48 tok/s |
| **4 路** | **3.87–3.92 s** | **131–132 tok/s** | **33–34 tok/s（同一波，无排队）** |

换 4 条不同 prompt（各约 50 tok）时幅度略小、方向一致：2 路聚合 59–79、4 路聚合 87–108
（每路 22–34 tok/s）。

结论是**两条一起成立**：4 路让**聚合吞吐上升**（单路 63–68 → 2 路 92–94 → 4 路 131–132 tok/s，比单路
高约一倍），同时让**每路变慢**（≈67 → 46 → 33 tok/s）——slot 的显存本来能装专家，并发把每请求的
速度让给了总吞吐和「不用排队」。（单路第一次请求在模型刚加载、专家缓存还冷时只有 ≈51 tok/s，
那是冷启动值，不是稳态。）

同一张卡、同一档位，旧的 2 路 × 256K 在 4 路时是「两波串行、聚合 85.8 tok/s、后两路掉到 21.5」；
现在 4 路真的同时在跑。加载后显存 11.5–11.8 / 12 GiB，批量窗口统计 avg 3.9 rows / 131–140 rows/s，
routed entries 命中 VRAM 92% / PCIe 1.7% / CPU 6% 左右，expert cache 命中率 93–97%。

**代价与预期**：

- 收益：**不用排队**（TTFT 从「等一整轮」降到 1 s 级）+ **聚合吞吐上升**（本机 2 路 ≈93 → 4 路 ≈131）；
- 代价：**每路变慢**（本机 ≈67 → 33 tok/s，约 -50%）。官方 12G 表同向：N=2 106 → N=4 122 tok/s
  （1K prompt；8K prompt 时 63 → 66），并写明「12G 卡上并发让单请求慢 11–24%」——那是官方配置上的
  参考值，不等于本机数字；
- 冷长 prompt 仍会排队：128K 首读约 1.5–2 分钟（prefill 约 1200 tok/s），一次只读一个；
- 想单路最快就 `STRATA_PARALLEL=` 留空 / 写 1，并把 `STRATA_KV` 换回 `int8`。

**验证**（模型被空闲释放后 `/slots` 是空数组，先发一次请求再查）：

```bash
pixi run smoke     # 或任意一次请求，把模型加载起来
pixi run slots     # 应见 4 个 slot，每槽 n_ctx=131072
```

这个家族在 Strata 里有专项引擎：**0.2.26 起是独立程序 `strata-q4-lite`**（起始版本 **0.1.74**；0.2.30 起装不下卡时可改走主引擎），
**0.2.32 起 NVIDIA（以及 Intel Arc / Mac）改走主引擎 `strata`**，0.2.34 起镜像里已不再提供那个独立程序
（引擎几何仍是 `q4_lite`，镜像里在 `components/shapes/q4_lite/`，可执行文件也叫 `strata`）。`.strata` 三档
和 Unsloth GGUF 都跑在主引擎上（0.2.34 里是 **0.1.84**）。`MODEL` 直接写档位名，
`STRATA_FAMILY` 必须写成 `qwen4-35b-a3b`。长上下文靠 int8 KV（10 个 full-attention 层的 K/V，
30 个 GDN 层只保留固定状态），另有 PLE n-gram 表、MTP 草稿层和可选的视觉塔（`mmproj`，约 0.9 GB）。

- 想看图片：`.env` 设 `STRATA_VISION=on`，多下 0.90 GB（`mmproj-BF16.gguf`）；12G 卡默认用 **CPU** 读取器
  （`vision_reader.default_mode`：24 GB 以下走 CPU，把显存留给专家，约 1 s/张）。默认 `off` 时客户端发图片会被
  服务端 400 拒绝（`this server was started without the vision encoder`）。`.strata` 三档从 0.2.32 起随主引擎走，
  **同样能读图片**；0.2.27 时代那条「`.strata` 不支持图片」说的是当时独立的 `strata-q4-lite` 主机。

### 镜像要求：0.2.26+

`strata-q4-lite` 0.1.74 第一次随 Strata **0.2.26** 发布（`0.2.25` / `0.2.26` 没推镜像，ghcr 上从 0.2.27
起能直接拉）。路线分三步：**0.2.26 起**用 `strata-q4-lite` 引擎（0.1.74）；**0.2.30 起**档位装不下卡时 NVIDIA
可改走主引擎（`STRATA_QWEN4_ON_MAIN=1` / `0` 强制任一路）；**0.2.32 起** NVIDIA 全面改走主引擎，**0.2.34 起
镜像里不再有 `strata-q4-lite` 程序**。本仓库钉的 `0.2.34-cuda13` 自带主引擎 **0.1.84**。`0.2.24` 及更早的
镜像跑不了这个家族，切过去会起不来。

```bash
grep '^STRATA_IMAGE=' .env     # 应为 ghcr.io/niko1221/strata:0.2.34-cuda13
pixi run model-35b
```

核对镜像里的引擎版本（`com.strata.engine` 报的就是主引擎包，0.2.34 为 `0.1.84-linux-x86_64-cuda-cuda13`）：

```bash
docker run --rm --entrypoint sh ghcr.io/niko1221/strata:0.2.34-cuda13 \
  -c 'strata --version; ls $STRATA_COMPONENTS_DIR/engine'
# strata 0.2.34 (build 0.1.84; python 3.12.15 at /opt/strata/terminal/python/bin/python3)
# 0.1.84-linux-x86_64-cuda-cuda13
```

`pixi run model-35b` 在镜像低于 0.2.26、或读不出版本号（`latest-cuda13` / 不带 tag）时会直接拒绝（exit 2）：
`.env` 不改、容器不重建，正在跑的服务不受影响。改好 `STRATA_IMAGE` 再执行同一条命令即可。

> 上下文只按 10 个 full-attention 层算 KV（其余 30 个 GDN 层是固定状态），所以 128K 也只占约 2–3 GB 内存，
> 12G 卡 + 64 GiB 内存的默认配置足够。`pixi run model-35b` 默认写 `STRATA_CONTEXT=128k`；内存紧张时手动改
> `32k` / `64k` 即可，prompt 预填速度约 1200 token/s（128K 满上下文首读约 1.5–2 分钟）。

## Inkling 2 Mini（Thinking Machines Lab）

Strata 0.2.21 起的镜像自带 `strata-inkling`（0.2.21 里是 **0.1.67**，0.2.34 里是 **0.1.83**；
用 `ls $STRATA_COMPONENTS_DIR/shapes/inkling2/engine` 核对，label `com.strata.engine` 报的是主引擎）。
0.2.20 起这个引擎把 Inkling 纳入 GPU + 内存 + CPU + SSD 的**四级 MoE**：显存装不下的冷专家自动放到内存/SSD，
32K 以上上下文还会自动把 KV 卸载到 host。0.2.19 镜像里只有 0.1.65，没有这层机制，12 GiB 卡跑 SQ-10 32K 会因
3072 个专家全部进显存而 CUDA OOM，所以本仓库当时把默认镜像从 0.2.19 升到了 0.2.21（现为 0.2.34）。
26.4B 参数、每 token 激活 3.4B（中间层循环 3 次，
按 48 次虚拟访问算 5.4B），支持 1M 上下文、文字 + 图片输入、OpenAI 兼容的 tool calling。

| 项目 | 值 |
|---|---|
| 权重来源 | `strata-engine/Inkling-2-Mini-Strata`（HuggingFace / 魔搭均有，见 [strata.md](strata.md#国内网络modelscope-或-hf-镜像)） |
| 启动参数 | `STRATA_FAMILY=inkling-2-mini` + `STRATA_MODEL=SQ-10` |
| 分档 | `SQ-10`（默认）/ `SQ-15` / `SQ-20` |
| 上下文 | 默认 32K；可选 8K / 32K / 64K / 128K / 256K（模型本身最长 1M） |
| 显存 / 内存 | 12 GiB 卡 + 16 GiB 内存起；`SQ-10` 在 12 GiB 卡上 32K 可用（约 11.7 / 12.2 GiB 显存，少量冷专家落内存/SSD） |
| 磁盘 | 11–20 GB（含默认可选的 Vision 分片 0.64 GB） |
| 并发 | `STRATA_PARALLEL` 可到 64，默认 1 |
| 草稿层 | 内置 DSpark Block-8，无需另配 |

| 档位 | 下载 | 推荐显卡 | 启动需内存 | 与原模型一致率 |
|---|---:|---:|---:|---:|
| `SQ-10` | 10.47 GB | 12 GiB（也支持 8 GiB / 780M / Strix Point iGPU） | 16 GiB | 92.35% |
| `SQ-15` | 14.35 GB | 16 GiB；12 GiB 卡 + 24 GiB 内存走 hybrid | 24 GiB | 96.68% |
| `SQ-20` | 19.35 GB | 24 GiB 卡 / 32 GiB 统一内存 | 32 GiB | 100%（逐位一致） |

选择建议：

- 本项目默认的 12G 卡 → `SQ-10`：32K 上下文下显存约 11.7 / 12.2 GiB，引擎会把装不下的冷专家自动放到内存/SSD
- 16G 卡 → `SQ-15`，质量明显更好
- 24G 卡 / 统一内存 32 GiB 以上 → `SQ-20`，和原模型逐位一致
- 想看图片：`.env` 设 `STRATA_VISION=on`，多下 0.64 GB，12G 卡上图片读取器跑 CPU

> 显存内加载未在本仓库逐档实测（开发机 `nvidia-smi` 报 NVML 错误、没有可用 GPU）。
> 上表的显存 / 内存数字来自官方模型卡与 Strata `inkling_fit` 规则（0.2.21 起；0.2.21 引擎 0.1.67，0.2.34 为 0.1.83），
> 下载体积与 `strata launch --plan` 的输出一致（镜像内已核对）。

> Hy4-Flash（`strata-engine/Hy4-Flash-Strata`）需要 64 GiB 内存和约 130 GB 磁盘，暂未纳入本容器。
