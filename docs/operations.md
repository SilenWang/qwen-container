# 前置条件、任务与排障

## 前置条件

| 项目 | 要求 |
|---|---|
| 系统 | Linux x86-64（WSL2 可用） |
| GPU | NVIDIA RTX 20/30/40/50，12G 显存起；GTX 10 / P100 / V100 用 cuda12 镜像 |
| 驱动 | cuda13 镜像要 580+；cuda12 镜像 575+ |
| Docker | Docker Engine + `docker compose` v2 + nvidia-container-toolkit |
| pixi | 用于安装依赖与跑任务 |
| CPU | 支持 AVX2，核心越快越好（专家在 CPU 侧算） |
| 内存 | 32 GiB 起；Flash-Next `IQ2_XS` 约需 46 GiB，建议 64 GiB；Qwen4-35B-A3B `UD-Q4_K_XL` 推荐 64 GiB；Inkling `SQ-10` 16 GiB 起 |
| 磁盘 | 数据目录建议 NVMe：Flash-Next 66–84 GB，Qwen4-35B-A3B 约 64 GB（下载 37 GB + 本地准备 27 GB），Inkling 11–20 GB（另加镜像） |

`docker` 是宿主级服务，无法由 pixi 安装；其余依赖（python / curl / jq）都由 pixi 提供。

## 环境自检

```bash
pixi run preflight
```

检查 docker / GPU 运行时 / 驱动版本 / AVX2 / 内存 / 磁盘 / 端口 / 已下载的模型 / 解析后的容器参数。
自检会按 `.env` 里当前的模型和档位核算内存与磁盘需求；切换模型后再跑一次即可。

## 常用任务

```bash
pixi run up            # 启动（首次下载当前模型）
pixi run logs          # 跟随日志
pixi run ps            # 容器状态 / 健康检查
pixi run key           # 打印 API key（要等容器 healthy 之后才有）
pixi run smoke         # 冒烟：健康检查 + 模型列表 + 一次补全 + 吞吐
pixi run slots         # 并发槽位自查：/slots 的 slot 数与每槽 n_ctx（4 路 × 128K = 4 个 131072）
pixi run reload-check  # 空闲卸载 → 下一次请求 → 重新加载（只做一次，失败打印现场）
pixi run longctx       # 长上下文召回实测（needle）
pixi run idle-logs     # 空闲释放看门狗日志
pixi run gpu-logs      # GPU / API 健康探测历史（healthcheck 每 30s，Docker 保留最近 5 条）
pixi run gpu-recover   # GPU 设备失权后的人工恢复（restart strata；先保存现场）
pixi run test          # 单元测试：空闲释放 / 健康检查（含三节点 GPU 探测）/ 卸载-重载自检
pixi run recreate      # 改了 .env 后按新配置重建容器
pixi run restart       # 重启（不重读 .env）
pixi run stop          # 停止（卸载模型，释放显存与内存）
pixi run down          # 停止并移除容器
pixi run config        # 只看解析后的 compose 配置
pixi run pull          # 更新镜像
pixi run shell         # 进容器
```

`pixi run longctx` 默认按 `.env` 的上下文挑深度（8K / 16K / 32K / 64K 中放得下的），也可以指定：

```bash
pixi run longctx -- --depths 4096,16384,32768
```

## 模型切换

一个服务，三套参数。切换只改 `.env` 的三行并重建容器：

| 想跑 | 命令 | 结果 |
|---|---|---|
| Qwen3.8-Flash-Next（默认） | `pixi run model-flash` | `FAMILY=qwen` / `MODEL=IQ2_XS` / `PRESET=flash-next` |
| Qwen4-35B-A3B | `pixi run model-35b` | `FAMILY=qwen4-35b-a3b` / `MODEL=UD-Q4_K_XL` / `PRESET=qwen4-35b-a3b`（**需 0.2.26+ 镜像**，当前 `0.2.34-cuda13`；0.2.34 里 Qwen4 走主引擎 0.1.84，见 [models.md](models.md)） |
| Inkling 2 Mini | `pixi run model-inkling` | `FAMILY=inkling-2-mini` / `MODEL=SQ-10` / `PRESET=inkling-2-mini` |

所有模型共用一个数据目录：权重、预处理包、各自的 preset 都保留，切回来不用重新下载。
Inkling 2 Mini 走魔搭（`resolve/master`）或 HuggingFace，下载源配置见
[strata.md](strata.md#国内网络modelscope-或-hf-镜像)。
12G 卡一次只加载一个模型，重建容器会先卸载旧模型、释放显存。

只想换档位（例如 Flash-Next 的 `IQ2_XS` → `IQ3_S`）：改 `.env` 的 `STRATA_MODEL`，`pixi run recreate`。

切到 Qwen4-35B-A3B 时脚本还会按 12G 卡写成 4 路 × 128K（`STRATA_CONTEXT=128k`、`STRATA_PARALLEL=4`、
`STRATA_KV=q4_0`、`STRATA_KV_RESIDENT=16384`），切回 Flash / Inkling 时写回各自的 `int8` / 自动并发 ——
Inkling 的引擎不收 `q4_0`。手调过的值（如 `STRATA_PARALLEL=1`）脚本不会顶掉，只会提示。详见
[models.md](models.md) 的「12G 卡默认：4 路 × 128K」。

改完并发 / 上下文后用 `pixi run slots` 验收：应看到 `STRATA_PARALLEL` 个 slot、每个 `n_ctx` 等于
`STRATA_CONTEXT`（`--max-context` 是**每槽**的，不会被 `--parallel` 等分）。模型被空闲释放时
`/slots` 是空数组（正常），先 `pixi run smoke` 发一次请求。

## 空闲释放

默认开启：30 分钟没有新请求就卸载模型，把显存和内存还回去；下一次请求由 Strata 自动重新加载。

实现方式是 `idle-unload` 辅助容器：它每 60 秒查一次 `/v1/status`，如果模型已加载、没有请求在跑，
且距最后一次请求超过 `STRATA_IDLE_UNLOAD_S` 秒，就调用 Strata 的 `POST /unload?wait=45`。辅助容器和
主服务用同一个镜像，不占 GPU，只读数据目录里的 API key（或 `.env` 的 `STRATA_API_KEY`）。

卸载是一次**结束引擎进程**的操作，Strata 自己最坏要 20s（QUIT）+ 5s（TERM）+ 20s（KILL）= 45s；
所以控制请求带 `?wait=` 先让正在跑的请求收尾，客户端超时（`STRATA_UNLOAD_TIMEOUT_S`，默认 90s）
必须大于它。看门狗只在响应确认 `status` 是 `unloaded` / `not loaded` 时才认为卸载完成，
其它情况按失败记日志，不去猜。

**重新加载由镜像里的 Strata 负责，仓库里没有这段逻辑**：下一次请求走
`serve/server.py` 的 `Service.ensure_loaded()` → `Engine.restart()`，用和首次启动完全相同的参数
重启引擎。所以「卸载后第一次请求加载失败」只能是引擎第二次启动失败，用下面一条命令复现取证：

```bash
pixi run reload-check
```

它只做一次完整往返（`loaded=true` → `POST /unload` → 确认 `loaded=false` → **只发一次** chat
→ 确认 `loaded=true`），任何一步失败都退出码 1，并打印：`/v1/status`、`/v1/models`、容器状态、
healthcheck 历史与持久日志、最新 engine log 尾部、容器内 GPU 设备可访问性与 `nvidia-smi`。
脚本故意不重试——重试会把「第一次为什么失败」的现场抹掉。

```bash
# .env
STRATA_IDLE_UNLOAD_S=1800   # 秒；0 = 关闭
STRATA_IDLE_POLL_S=60       # 检查间隔；阈值误差不超过这个值
```

改完 `pixi run recreate`。看它做了什么：`pixi run idle-logs`；`pixi run ps` 里会多一个
`qwen-idle-unload`。卸载后 `/v1/models` 仍会列出模型（状态 `unloaded`），第一次请求会等模型重新加载。
释放的是引擎进程的显存和匿名内存；模型文件可能仍留在内核页缓存里（可回收内存），系统需要时会自动让出。

不想用这个辅助容器就设 `STRATA_IDLE_UNLOAD_S=0`；主服务本身不受影响。

## 数据落在哪

| 内容 | 路径 | 说明 |
|---|---|---|
| 模型权重（所有模型） | Qwen：`./strata-data/Strata-data/models/<家族>/<档位>/`；Inkling：`./strata-data/Strata-data/models/inkling-2-mini/` | 首启自动下载；可用 `STRATA_DATA_DIR` 换位置 |
| 预处理包 + 草稿层 | `./strata-data/Strata-data/packs/` | 本地生成，约 2 GB |
| preset（运行参数 / 调参结果） | `./strata-data/config/strata/launch-presets/` | 每个模型一个 preset，切换互不覆盖 |
| API key | `./strata-data/state/api-key` | 首启自动生成，`pixi run key` 查看（要等 healthy） |

这些都在 `.gitignore` 里，不会提交；删容器或换镜像都不会丢。

## 排障

**起不来，日志说找不到模型文件**：数据目录里没有对应档位的 GGUF。如果是手动放的模型，按
[docs/strata.md](strata.md#复用已经下载好的模型) 指 `STRATA_DATA_DIR` 或用 `MODEL_PATH`；否则让它自己下载。

**端口被占用**：改 `.env` 的 `STRATA_PORT`，改完 `pixi run recreate`。

**报 “The engine in this image does not match this computer's graphics card” 或启动即退出**：镜像档位与驱动不匹配 ——
cuda13 要驱动 580+；驱动 575–579 或 GTX 10 / P100 / V100 换成 `cuda12` 镜像
（`STRATA_IMAGE=ghcr.io/niko1221/strata:0.2.34-cuda12`）。

**一直 `starting`**：首次启动在下载模型，看 `pixi run logs` 的进度；下载可断点续传，中断后重新
`pixi run up` 会接着下。

**`pixi run key` 报 “There is no API key for that launch”**：容器还在下载 / 加载，key 要到服务跑起来才生成。
等 `pixi run ps` 显示 `healthy` 再取；想自己定 key 就在 `.env` 里设 `STRATA_API_KEY`（16 字符以上）。

**`pixi run smoke` 报“服务在 3600s 内没有就绪”**：首启下载可能超过 1 小时。
`STRATA_READY_TIMEOUT=21600 pixi run smoke` 放大等待时间，或者先 `pixi run ps` 等到 healthy 再跑。

**`smoke` / `longctx` 说“返回内容为空”**：模型把 max_tokens 用在了思考段。脚本默认已用
`chat_template_kwargs.enable_thinking=false` 关掉思考，并在正文为空时自动放大预算重试一次；
仍为空就调大 `SMOKE_MAX_TOKENS` / `LONGCTX_MAX_TOKENS`。

**带图片的请求 400：`this server was started without the vision encoder (run setup again and choose 'vision')`**：
这句是**镜像里的 Strata 服务端**说的（`serve/server.py` 的 `Service.prepare`：请求里带图片，而这次启动
`self.vision is None`——没有加载图片读取器）。**不是模型不支持**：Qwen4 的 Unsloth GGUF 档（`UD-Q4_K_XL` 等）
在 0.2.34 有图片读取器（`mmproj-BF16.gguf` 0.90 GB + `strata-vision`，跑 CPU），只是本仓库默认
`STRATA_VISION=off`，启动时没有加载它，所以客户端一发图片就 400。

打开：

```bash
# .env
STRATA_VISION=on          # off / on / gpu / cpu
pixi run recreate         # 首次启动会多下 0.90 GB 的 mmproj-BF16.gguf，并按新配置重建容器
pixi run ps               # 等 healthy
curl -s http://127.0.0.1:8080/health    # 要看到 "images": true
```

影响：重建会中断服务约 20 秒；权重 / trunk view / pack 不重下，只多 0.90 GB（`mmproj-BF16.gguf`，
sha256 `db3ccef7…a70e`）；**24 GB 以下默认用 CPU 读取器**（`vision_reader.default_mode` /
`GPU_MIN_VRAM_GB = 23.5`：低于 24 GB 的卡走 CPU 版 `strata-vision`，把显存留给专家；12G 卡因此约 1 s/张、
不占显存）。显式 `STRATA_VISION=gpu` 才会用卡上的读取器——NVIDIA 单卡上它在第一张图时启动、空闲 120 s 归还
显存。`/v1/models` 的 `architecture.input_modalities` 会从 `["text"]` 变成 `["text","image"]`。

开完仍是 `images: false` / 还是 400：看服务端日志有没有下面两句，它们说明**这个引擎包没有图片读取器**，
不是配置问题：

- `the picture reader program (strata-vision) is not in the engine package yet: pictures are off for now`
  （setup 阶段；可核对 `ls $STRATA_COMPONENTS_DIR/engine/<版本>/strata-vision`——0.2.34 里主引擎包与
  `components/shapes/q4_lite/engine/<版本>/` 各有一个）
- `Qwen4-35B-A3B: this engine does not read images yet (no images=1 in its --info --kv line)`（启动阶段）

逐档：Unsloth GGUF（`UD-Q4_K_XL` / `UD-IQ4_XS` / `UD-IQ3_XXS`）有读取器；`.strata` 三档
（`Compact` / `Balanced` / `Ultra`）从 0.2.32（NVIDIA）/ 0.2.33（AMD）起改走主引擎，**同样能读图片**——
`qwen4_family.MAIN_ROUTE_PICTURES` 对 `cuda` / `hip` / `sycl` 都是 True，`vision_ready()` 按主引擎路由判定。
`STRATA_BUILD_FLAG_READY["vision"] = False`（`qwen4_family.py:1339`）只描述**旧的独立 `strata-q4-lite` 主机**
（见其上方的注释），而 0.2.34 已没有任何后端跑那台主机（`has_q4lite()` 恒 False）。**不要为了绕过 400 去改
服务端校验**——400 是"这次启动没加载读取器"的正确答复。

**空闲卸载后第一次请求 503 / 一直起不来（Qwen4 也一样）**：先跑 `pixi run reload-check`，它会把
现场一次收齐。按输出分三种：

| 现象 | 含义 | 处理 |
|---|---|---|
| `gpu=eperm(...)` / `gpu=missing(...)` | 容器丢了 GPU 设备访问（SIL-1041），引擎第二次启动拿不到显卡 | `pixi run gpu-snapshot` 留档，再 `pixi run gpu-recover`（= `docker compose restart strata`） |
| `models=empty` 且 API 正常 | 引擎已经死了、模型列表为空，下一次请求同样起不来 | 看 engine log 尾部最后一屏；`gpu=ok` 时多为引擎自身拒绝启动（下面一行） |
| engine log 尾部有 `strata generate: ...` | 引擎自己说了不能启动的原因（缺 prepared 文件、内存/显存不够、参数不认识……） | 按那一行处理 |

**重载会重试，别把 3 段引擎日志当成 3 次请求。** `exit code 1` 只是**单次启动**不重试：
`transient_start_failure()`（间隔 2 / 4 / 8 秒，最多 `STRATA_START_RETRIES`=3 次）排除 `rc == 1`
（rc=1 表示引擎在 stdout 说过原因）。但重载走的是 `Service.ensure_loaded()` →
`Engine.restart(tries=3)`（`serve/server.py:1411`，v0.2.34），它对任何 `RuntimeError`
（`EngineDied` 是它的子类）**每 15 秒再起一次，最多 3 次**：engine log 里会看到 3 条间隔约 15 秒的
`engine started` 和 `[strata] the engine did not start (try N of 3); again in 15 s`，同一个请求最终才拿到
503（总共多花约 30 秒）。间隔 2/4/8 秒的重复启动则是单次启动内部的 transient 重试。所以排障时
「一次请求 → 3 段引擎日志」是同一次故障；`exit code 1` 之后也不会再触发 transient 重试。

**先分清是服务端还是调用方（只读，不需要卸载）**：卸载后的第一个请求只要到达 Strata，就一定会先写
`[strata] loading the model again (it was unloaded) ...`，再写一条**带时间戳**的
`[strata] <时间> engine started: ...`（这行在 spawn 之前写，启动失败也有）。所以按 engine log 的时间点判：

- 故障时刻有这两行 → 请求到了 Strata，是引擎起不来：看尾部原因（`strata generate: ...`）或 `gpu=`；
- 故障时刻前后**一条 `engine started` 都没有** → 请求没到 Strata（地址/端口、代理，或 401 鉴权被拒——
  鉴权在加载前，不会触发启动）。这种情况服务端不可能留下证据，要查调用方那一次的状态码 / URL / 时间。

量级参考（同一台部署实测）：首次启动（同一个引擎、同一套参数）从 `Starting the engine...` 到
`The model is loaded and answering.` 用了 **30.0 秒**；而推理请求实测有 **123.5 秒**仍正常返回。
所以「调用方等不及冷加载」这个解释，要先用调用方自己的超时配置否定掉再采信。

`/data/state/health.log` 会留下每次探测的 `api/gpu/loaded/models`，对照失败时间点就能看出是设备失权
还是引擎自身退出。

**切了模型但服务还是旧的**：`.env` 改了没重建容器。`pixi run recreate`；`restart` 不重读配置。

**镜像升到 0.2.21 后第一次切到 Inkling 2 Mini**：0.2.21 起镜像自带 `strata-inkling`（0.2.34 里是 0.1.83），
不需要另装，也不需要首启升级（组件目录只读不影响）；切换只会下载模型包。老镜像（0.2.11）不认这个 family，`FAMILY` 写 `inkling-2-mini` 会报模型不存在 ——
先 `pixi run pull` 再 `pixi run recreate`。

**Inkling 在 12 GiB 卡上 32K 就 CUDA OOM**：引擎要 ≥ 0.1.66 才会把装不下的冷专家放到内存/SSD。
0.2.19 镜像自带的是 0.1.65，它会把 3072 个专家全塞进显存（日志里 `experts 8.60 GB` 一个不少），
12 GiB 必然爆。用 0.2.21 及以上镜像（0.2.21 内置 0.1.67，0.2.34 为 0.1.83）即可，日志会显示
`Engine for Inkling-2-Mini` 为对应版本（≥ 0.1.66）且专家数少于全量；不需要手动 `strata update`。

**空闲卸载后第一次请求 503，容器内 `nvidia-smi` 报 `Failed to initialize NVML: Unknown Error`**（SIL-1041）：
长跑的 `qwen-strata` 容器会失去 NVIDIA 设备 cgroup 访问 —— `open('/dev/nvidiactl')` 返回 `EPERM`，
而 `/dev/null` 等标准设备正常；此时 API 还活着、模型 `loaded=false`，重新加载时引擎以
`exit code 1` 退出。

**重载会重试 3 次，再 503**：`exit code 1` 不触发单次启动内部的 transient 重试
（`transient_start_failure()` 排除 `rc == 1`），但重载走 `Engine.restart(tries=3)`，对任何
`RuntimeError`（含 `EngineDied`）每 `RESTART_RETRY_S=15` 秒再起一次、最多 3 次，最终响应体是
`the engine process ended: exit code 1`。07:46–07:47 那串约 15 秒间隔的 `engine started` 正好对上
`RESTART_RETRY_S=15`，按 v0.2.34 的代码更可能是**同一个请求的重载重试**（旧文档写成「重复的客户端请求」，
与实现不符，已改正）。间隔 2 / 4 / 8 秒的才是 transient 分支（引擎 stdout 无输出、`rc != 1`、非崩溃），
最多 `STRATA_START_RETRIES`（默认 3）次，且它是每次启动内部的循环，首次启动和重载都一样。

`docker restart`（不是 `recreate`）可恢复；设备失权不会自愈。

**根因（本机已确认）**：NVIDIA Container Toolkit 的 legacy hook（本机 1.20.1，`config.toml`
的 `mode=auto` 仍选 legacy）只把设备写进容器创建时的过滤规则，不写进 systemd 的
`50-DeviceAllow.conf`；宿主执行 `systemctl daemon-reload`（snapd 自动刷新等，本机
11-29 04:48 连续 5 次）时，systemd 按自己那份清单重建设备过滤规则，NVIDIA 的 `195/507`
不在清单里 → 长跑容器突然 `EPERM`。NVIDIA troubleshooting 有同条目；`--gpus all` 本身
不写 `DeviceAllow`，显式 `--device` 才会。

**仓库内 workaround**：`strata` 保留 `gpus: all`（负责注入驱动库），并显式
声明 `/dev/nvidiactl`、`/dev/nvidia0`、`/dev/nvidia-uvm`，让它们进入 `DeviceAllow`；
不使用未验证的 `/dev/nvidia-uvm-tools`。

边界：固定的是**设备节点路径**；major/minor 在创建容器、生成 OCI/spec 时按节点当时的
值 `stat` 得出，驱动换号会在**下次创建/重建容器**时自动跟随（已在运行的容器仍记着旧号）。
当前只覆盖 `nvidia0`（**单卡**）；上多卡或 MIG 时要同步增加 `/dev/nvidia1…` 或 MIG 节点
——漏列会让容器起不来（fail fast），或 reload 后其余卡掉。
彻底方案（切 CDI 或升级 Toolkit）另行评估。**应用本改动会重建 `strata` 并截断
`/data/state/strata/launch/*.engine.log`，重建前先留档。**

**部署后验收**（`docker compose up -d` 之后）：

```bash
CID=$(docker inspect -f '{{.Id}}' qwen-strata)
sudo grep -E '195|507' "/run/systemd/transient/docker-$CID.scope.d/50-DeviceAllow.conf"
systemctl show "docker-$CID.scope" -p DevicePolicy -p DeviceAllow
docker ps --filter name=qwen-          # qwen-strata healthy
pixi run smoke                         # 模型能加载并回答
```

`50-DeviceAllow.conf` 里出现 `/dev/char/195:255`、`195:0`、`507:0` 三项 = 修复生效。
真正的验收是**下一次真实 `systemctl daemon-reload` 之后 `gpu=ok` 仍为 ok**；不要在忙碌的
生产机上主动 reload 去验证。

**告警可达性（尚未实现）**：`healthcheck` 的 `unhealthy` 只是一个状态信号
（`restart: unless-stopped` 不会因此重启），`gpu-logs` 也只回看最近 5 条探测。要做到
「一分钟内有人知道」，还需要宿主侧一个薄的出口（cron / systemd timer 读
`docker inspect .State.Health` 发到现有通知渠道），列为后续增强。

先取证（只读），再重启 —— 下一次 launch 会覆盖 `/data/state/strata/launch/*.engine.log`：

```bash
docker inspect qwen-strata --format '{{json .State.Health}}'
docker exec qwen-strata sh -lc 'nvidia-smi; ls -l /dev/nvidia*'   # NVML Unknown Error 即命中
docker inspect qwen-strata --format 'Memory={{.HostConfig.Memory}} oomkilled={{.State.OOMKilled}}'
nvidia-smi                                                        # 宿主正常 = 容器设备句柄失效
sudo dmesg -T | grep -i -E 'NVRM|Xid|fallen off|oom'
```

恢复：`pixi run gpu-recover`（= `docker compose restart strata`）。不要用 `recreate`，它会覆盖引擎日志。
（`restart` 是恢复手段；`recreate` 只用于改配置，且会截断 engine log，取证阶段不要用。）

> **部署注意**：healthcheck 是容器配置项，合并本次改动后第一次 `docker compose up -d`
> 会**重建** `qwen-strata`；重建时的 launch 会截断 `/data/state/strata/launch/*.engine.log`。
> 重建前先留档现有现场：`docker inspect qwen-strata --format '{{json .State.Health}}'`、
> `docker compose logs strata` 以及当前 engine log。恢复用 `pixi run gpu-recover`
> （`restart`），别用 `recreate`——它会让引擎重新 launch 并截断日志。

监控：`pixi run gpu-logs` 读 `qwen-strata` 的 healthcheck 历史，判定逻辑在
`scripts/healthcheck.py`：`/health` 可达 **且** `/dev/nvidiactl`、`/dev/nvidia0`、
`/dev/nvidia-uvm` 都能打开才算 healthy，输出形如 `api=ok gpu=ok loaded=false`；
某个节点打不开时写 `gpu=eperm(/dev/nvidia-uvm)`。Docker 只保留最近 5 条（约 2.5 分钟）。

**设备失权取证**：主容器侧的 cgroup / eBPF / DeviceRequests 证据在**宿主机**上跑：

```bash
pixi run gpu-snapshot        # 写到 output/gpu-snapshot-<时间>.txt
```

它只读（不 restart / recreate / rm），收集 `DeviceRequests`、`/proc/<pid>/cgroup`、
`systemctl show <scope> -p DevicePolicy -p DeviceAllow` 与
`/run/systemd/transient/<scope>.d/50-DevicePolicy.conf`、`50-DeviceAllow.conf`
（这次故障最关键的一环：NVIDIA 是否在 systemd 的设备清单里）、`bpftool cgroup show` /
`prog show`、宿主与容器内 `/dev/nvidia*` inode、容器内 `open` errno、
近 24h die/oom/kill/destroy/restart、宿主 `nvidia-smi` 与 dmesg；工具缺失或无权限时写
`SKIP` / `NO-PERM`。不需要 privileged，也不需要把 docker socket 挂进容器。

健康检查语义：`scripts/healthcheck.py` 用 `/health` 可达 + **三个** GPU 设备节点均可打开判定
（`nvidiactl` / `nvidia0` / `nvidia-uvm`，靠 `STRATA_GPU_DEVICE` 或 `--gpu-device` 覆盖，
逗号分隔）；`loaded=false`（空闲卸载）是 **healthy**，任一节点打不开才是 **unhealthy**。
输出一行 `api=... gpu=... loaded=... models=...`，并追加到 `/data/state/health.log`
（保留最近 5000 行；Docker 自己的 `.State.Health.Log` 只有 5 条、约 2.5 分钟，事后查不到）。
`models=` 是 `/v1/models` 的形态：`listed` / `unloaded`（列着但没加载，下次请求会自动加载）/
`empty`（**API 活着但模型列表为空**：Strata 只在已卸载或 `idle_unload_s>0` 时列出模型，
空列表说明引擎已经起不来）/ `unknown`（没有 key，问不到）。镜像自带的那条健康检查用
`/v1/models` 是否非空，会把正常卸载误判成 unhealthy。

**整机卡住 / 内存被吃满**：Strata 要往内存里装几十 GB，首次加载 1–3 分钟机器很卡属正常；
长期不够就换小档（Flash-Next 用 `Q2_0` / `coder`，Qwen4-35B-A3B 用 `UD-IQ4_XS` / `UD-IQ3_XXS`）或在 `.env` 设
`STRATA_RAM_KEEP_GIB=8` 给系统留内存。

**很慢、磁盘灯常亮**：内存不足，专家在从 SSD 读。换小档，或确认数据目录（`STRATA_DATA_DIR`）在 NVMe 上。

**长上下文首轮特别慢**：prefill 是瓶颈，属预期；长会话尽量复用上下文，或用 `pixi run longctx`
实测召回与端到端速度。
