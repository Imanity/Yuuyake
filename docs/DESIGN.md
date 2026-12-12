# 设计文档

本文记录系统结构和关键决策。阶段目标见 [PLAN.md](PLAN.md)，部署与运维见 [OPERATIONS.md](OPERATIONS.md)。

## 总体结构

```text
            ┌──────────────── 阶段 0（已实现）────────────────┐
相机源 ──► sources/<源>  ──►  collector  ──►  raw/ + index/frames.sqlite
(气象厅…)   URL/解析/目录      窗口·轮询·补采·健康检查
            └────────────────────────────────────────────────┘
                                     │
          ┌──────────────┬───────────┼──────────────┬──────────────┐
          ▼              ▼           ▼              ▼              ▼
        viz/         labeling/   glowindex/      forecast/     （预报存档）
      浏览·延时      人工/VLM 标注   逐帧 CV 指数    物理核心+标定    MSM/卫星/AOD
      derived/viz    labels/        derived/glowindex               derived/forecast
```

所有下游模块只读 `raw/` 和索引，结果写到各自目录，用 `(camera_id, ts_utc)`（帧级）或 `(camera_id, event_date, event)`（事件级）关联。这样采集器可以独立长期运行，下游可以随时重算。

## 模块

| 模块 | 职责 | 状态 |
| --- | --- | --- |
| `yuuyake.solar` | NOAA 太阳位置算法：几何高度角、方位角、日出日落 | 已实现 |
| `yuuyake.catalog` | 相机目录模型；方位角、朝向推算；叠加人工核实 | 已实现 |
| `yuuyake.sources.jma_volcam` | 气象厅相机页解析、URL 规则、从上游重建目录 | 已实现 |
| `yuuyake.httpclient` | 全局限速、重试、gzip、请求统计（标准库 urllib） | 已实现 |
| `yuuyake.jpeg` | 读 JPEG 头取宽高、识别占位图和截断 | 已实现 |
| `yuuyake.collector.windows` | 每台相机每天的日出 / 日落采集窗口 | 已实现 |
| `yuuyake.collector.service` | 常驻循环：每分钟一轮，并发取列表和新帧 | 已实现 |
| `yuuyake.collector.backfill` | 按 URL 规则补采已结束窗口里缺失的帧 | 已实现 |
| `yuuyake.collector.store` | 落盘与 SQLite 索引 | 已实现 |
| `yuuyake.collector.status` / `health` | 运行状态、`/health`、`/status`、`state/status.json` | 已实现 |
| `yuuyake.collector.stats` | 数据量统计、一年占用估算 | 已实现 |
| `yuuyake.viz` / `labeling` / `glowindex` / `forecast` | 后续阶段 | 只有模块说明 |

依赖原则：采集器（`collector`、`sources` 及其用到的公共模块）**只用标准库**，部署无需安装任何包；下游模块可以引入 numpy、Pillow、PyTorch 等，但放在 optional 依赖分组里，不能被采集器导入。

## 数据布局

数据根目录由 `YUUYAKE_DATA_DIR` 指定（本地默认 `./data`，VM 上部署用户的 `~/.local/share/yuuyake`）：

```text
raw/<source>/<YYYYMMDD>/<code>/<YYYYMMDDHHMMSS>.jpg   原图；日期和文件名沿用上游 JST 时间戳
index/frames.sqlite                                   帧与窗口索引（WAL 模式）
state/status.json                                     采集器每轮写一次的状态快照
derived/<模块>/...                                    下游派生结果（规划中）
labels/...                                            标注（规划中）
```

按日期分目录，是为了按天归档、迁移和清理（例如把旧月份整目录同步到对象存储）；按相机查询走索引，不扫目录。

### 索引表

`frames`（主键 `camera_id, ts_utc`）：

| 列 | 说明 |
| --- | --- |
| `camera_id` | `<source>:<code>`，如 `jma_volcam:31401` |
| `ts_utc` / `stamp` | 拍摄时刻 UTC ISO 8601 / 上游 JST 文件名时间戳（名义时刻，画面叠加的实际时刻可能早几秒） |
| `event` / `event_date` | 所属窗口：`sunrise` 或 `sunset`，JST 日期 |
| `minutes_from_event` | 相对当地日出 / 日落的分钟数（负为之前） |
| `sun_elev_deg` / `sun_az_deg` | 相机所在地的几何太阳高度角（不含折射）与方位角 |
| `path` / `bytes` / `sha256` / `width` / `height` | 文件信息 |
| `same_as_prev` | 与该相机上一帧字节完全相同（画面冻结） |
| `url` / `fetched_utc` / `via` | 来源 URL、取回时刻、`live` 或 `backfill` |

`windows`（主键 `camera_id, event_date, event`）：每个被轮询或补采过的窗口的日出 / 日落时刻、起止、应有帧数。标注、覆盖率统计都以它为单元。`meta` 表记录 `schema_version`。

## 采集器

### 采集窗口

- 每台相机、每个 JST 日期两个窗口：日出前 60 分钟到日出后 40 分钟，日落前 40 分钟到日落后 60 分钟（`config/collector.toml` 可调）。日出日落按相机所在经纬度计算（太阳中心在地平线下 0.833°）。
- 不对称的原因：朝霞的高峰在日出前（暮光期），晚霞的高峰在日落后；另一侧各留 40 分钟，作为同一事件里的「白天基线」帧。
- 窗口按分钟定义而不是按太阳高度角定义，直观、好解释；每帧都记录了太阳高度角，下游需要时可按高度角重新切。
- 每个窗口 100 分钟，每 2 分钟一帧，约 50 帧；每台相机每天约 100 帧。所有启用相机的两个窗口都采：朝东相机的日落窗口也有价值（反日方向的云被染色、地影）。

### 轮询流程

每分钟第 20 秒开始一轮（错开整分钟，等上游写完文件）：

1. 找出此刻处于「轮询窗口」的相机：轮询窗口 = 采集窗口 + 15 分钟尾巴（相机页经 CDN 缓存最多滞后 10 分钟，窗口末尾的帧要稍后才出现在列表里）。
2. 线程池（4 线程）并发处理这些相机，所有请求共用全局限速（4 次/秒）。每台：取相机页 → 解析帧列表 → 挑出拍摄时刻在采集窗口内、索引里没有的帧 → 逐帧下载。
3. 每帧校验：HTTP 200、内容类型是 JPEG、能读出尺寸、有结束标记、至少 1 KB。占位图和损坏图不入库，同一帧最多重试 3 轮。
4. 计算拍摄时刻的太阳位置，先写临时文件再原子改名，最后写索引。
5. 更新状态、写 `state/status.json`；有活动时每轮一条日志，空闲时每小时一条。

**为什么每分钟轮询，却是每 2 分钟一帧**：上游所有相机都是每 2 分钟出一帧，「每分钟一帧」在源头上不存在。每分钟轮询保证每一帧在出现在列表里之后约 1 分钟内被存下来。由于列表覆盖最近 1 小时，几分钟的重启或网络抖动不会丢帧。

**峰值负载**：最多约 90 台相机同时在窗口内时，每分钟约 90 次页面请求（多数命中 CDN 缓存）+ 约 45 张图片，约 2.3 次/秒，一轮 30–40 秒。

**为什么取列表而不是直接猜 URL**：列表给出确切文件名（秒位因相机而异），不会产生无效请求；猜 URL 只用于列表已经覆盖不到的补采。

### 补采

`collect backfill` 处理已经结束的窗口：按每台相机的帧间隔列出应有的分钟，跳过索引里已有的，其余按目录里该相机常见的秒位依次尝试（最多 3 个候选）。未命中同样返回 200 占位图、同样算一次请求，所以限速 2 次/秒，并且一个窗口开头连续 5 帧都取不到就放弃该窗口（相机停机或超出约 1 周的上游保留期）。超过 7 天的窗口直接跳过。

每天 22:30 JST 由 `yuuyake-backfill.timer` 跑一次 `--days 2`（昨天和今天），弥补 VM 停机、部署失败等造成的缺口；平时没有缺口时不发请求。

### 健康检查与监控

- 采集进程在 `127.0.0.1:8790` 提供 `GET /health`（200 / 503）和 `GET /status`（完整 JSON）。Remote Dashboard 每 5 秒探测一次 `/health`（超时 2 秒），所以健康检查只读内存状态。
- `/health` 判为异常的情况：
  - 采集循环超过 3 分钟没有心跳（或启动后迟迟未开始）；
  - 数据目录所在磁盘剩余空间低于 `min_free_gb`（默认 2 GB），此时同时暂停写入；
  - 连续 5 轮有活跃窗口但所有相机列表都取失败（上游不可达）。
- 日志写 stderr，在 systemd 下带 `<N>` 级别前缀，journald 记录级别，Dashboard 可按级别过滤。
- systemd 资源上限：`MemoryMax=200M`、`TasksMax=32`、`Nice=5`；常驻内存约 30–40 MB。

### 目录与朝向

- `config/cameras/jma_volcam.json` 由 `catalog build-jma` 从上游 GeoJSON 和各相机页生成（约 100 次请求，逐页间隔 1 秒）：位置、所监视火山、相机→火山方位角与距离、图像目录、帧间隔、常见秒位。
- `config/cameras/jma_volcam_overrides.json` 人工维护：目视核实的朝向和可信度、备注、`enabled` 开关。重建目录不会覆盖它。
- 实时采集以相机页给出的图像目录为准；如果和目录不一致，记一条警告（提示需要重建目录）。

## 部署拓扑

```text
GCP VM（e2-small，Ubuntu）
  yuuyake-collector.service   常驻采集，以部署用户运行，127.0.0.1:8790
  yuuyake-backfill.timer      每天 22:30 JST → yuuyake-backfill.service（oneshot）
  ~/apps/yuuyake/app          运行检出（detached HEAD）
  ~/apps/yuuyake/bin/deploy.sh 部署脚本（取版本→测试→同步单元→重启→健康检查，失败回滚）
  ~/.local/share/yuuyake      数据
  Remote Dashboard            登记于 /etc/remote-dashboard/projects.json：状态、CPU/内存、日志、重启、部署
```

## 扩展点

- **新相机源**：在 `sources/` 加模块（URL 规则、列表解析、目录构建），目录文件放 `config/cameras/<source>.json`；采集循环目前直接调用 `jma_volcam.parse_listing`，接入第二个源时把「取列表」抽象成源接口（`list_frames(camera) -> [ListedFrame]`），按 `camera.source` 分派。
- **预报存档**：建议作为独立的 `yuuyake-forecast-archive.timer`，与相机采集分开运行和监控（见 PLAN 阶段 0）。
- **存储外迁**：按日期分目录便于把旧月份同步到对象存储，本地只保留最近 N 天，见 OPERATIONS「硬盘占用」。

## 决策记录

| 日期 | 决策 | 理由 |
| --- | --- | --- |
| 2026-12-13 | 采集器只用标准库 | VM 上无需 venv / pip，部署和回滚只是 git 检出；依赖越少越不容易在长期运行中坏掉 |
| 2026-12-13 | 取相机页列表，不猜 URL | 秒位因相机而异，列表给出确切文件名；猜 URL 的未命中也会产生请求 |
| 2026-12-13 | 每分钟轮询，实际存储每 2 分钟一帧 | 上游只有 2 分钟一帧；每分钟轮询把发现延迟压到约 1 分钟 |
| 2026-12-13 | 原图文件名沿用上游 JST 时间戳，索引存 UTC | 便于和上游对照、人工排查；计算一律用 UTC |
| 2026-12-13 | 所有启用相机的日出、日落窗口都采 | 反日方向的染色同样有信息；按朝向筛选留给下游 |
| 2026-12-13 | SQLite 索引 + 文件系统存图 | 单机、低写入量，SQLite 足够；图片不进数据库，便于直接浏览和外迁 |
| 2026-12-13 | 窗口按分钟定义（日出 −60/+40，日落 −40/+60） | 直观可解释；太阳高度角逐帧记录，下游可再细分 |
