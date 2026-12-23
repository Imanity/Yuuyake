# AGENTS.md

给在本仓库工作的人和 AI 助手的规则。动手前先读本文件和 [docs/PROGRESS.md](docs/PROGRESS.md)。

## 项目是什么

Yuuyake（夕焼け）：面向日本的朝霞 / 晚霞（火烧云）预测。路线是「物理模型 + 统计标定」，用公开相机的实况图做弱标签来标定和微调。当前：采集气象厅火山监视相机在日出日落窗口内的图像，每天发布推测（本站基线和 Skyglow、sunsetglow 两个独立重写的对照组）并用 Claude 打分，网页（推测、回顾、看板）公开在 VM 的 8082 端口。

| 文档 | 内容 |
| --- | --- |
| [docs/PLAN.md](docs/PLAN.md) | 阶段规划、验收标准、风险 |
| [docs/DESIGN.md](docs/DESIGN.md) | 架构、模块、数据布局、采集器设计与决策记录 |
| [docs/PROGRESS.md](docs/PROGRESS.md) | 进度日志、当前状态、下一步 |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | VM 部署、监控、补采、硬盘占用、故障处理 |
| [docs/research/reference-models.md](docs/research/reference-models.md) | Skyglow 与 sunsetglow 两个开源模型的拆解与对比 |
| [docs/research/camera-sources.md](docs/research/camera-sources.md) | 公开相机源调研：条款、规格、朝向核实 |
| [docs/research/japan-forecast-roadmap.md](docs/research/japan-forecast-roadmap.md) | 日本数据源、物理与标定路线、CV 标注方案、法律要点 |
| [docs/research/evaluation-2026-12-18.md](docs/research/evaluation-2026-12-18.md) | 第一次回顾评估：标签质量、三种方法与两个气象模型的成绩、打分粒度、基线改法试验 |
| [docs/research/analysis-2026-12-22.md](docs/research/analysis-2026-12-22.md) | ECMWF 与 MSM 的取舍、采集窗口是否截断最佳时间、单点推测的调用量和耗时 |
| [docs/research/analysis-2026-12-23.md](docs/research/analysis-2026-12-23.md) | 本站基线的优化：v1 的问题、推荐的 v2 参数和样本外核对 |

## 仓库结构

```text
src/yuuyake/          Python 包（src 布局，部署时用 PYTHONPATH=src，无需安装）
  sources/            相机源适配器：URL 规则、页面解析、目录构建
  collector/          采集：窗口、常驻循环、补采、存储索引、健康检查
  forecast/           预报：模式选运行规则、Open-Meteo 客户端、三种推测方法、发布、存档与重做、评估
  labeling/           标注：视觉大模型弱标签（经 VM 上的 Claude Code 调用）
  web/                网页后端：只读接口、登录、人工打分（标准库 http.server）
  viz/ glowindex/     后续阶段（目前只有模块说明）
  solar.py catalog.py httpclient.py jpeg.py settings.py timeutil.py cli.py
config/collector.toml 采集器配置
config/forecast.toml  预报发布配置（模式、取点距离）
config/labeling.toml  弱标签配置（模型、思考深度、每事件帧数）
web/                  网页前端：原生 JS 模块 + Leaflet（vendor/），无构建步骤；js/glow.js、point.js 是推测方法的浏览器版
config/cameras/       相机目录：<source>.json 由脚本生成勿手改；<source>_overrides.json 人工维护
deploy/               systemd 单元、部署脚本、Remote Dashboard 登记片段
tests/                unittest 测试（不访问网络）
docs/                 规划、设计、进度、运维与调研文档
```

## 开发约定

- Python ≥ 3.11（VM 上是 3.14）。**采集器只用标准库**，`pyproject.toml` 的 `dependencies` 保持为空；后续阶段的依赖放进 optional 分组，且不得被 `yuuyake.collector`、`yuuyake.sources` 导入。
- 时间：内部一律用带时区的 UTC `datetime`；JST 只在边界换算（上游文件名、日期分组、显示）。不要用 naive datetime。
- 日志用 `logging`，库代码不 `print`；不在日志里写凭据或个人信息。
- CLI 统一走 `python -m yuuyake <命令>`，新功能加子命令，不另起散落脚本；一次性调研脚本放 `tools/` 并在文件头说明用途。
- 测试：`python -m unittest discover -s tests -t tests`（也兼容 pytest）。测试不得访问网络，用 `tests/helpers.py` 的 `FakeClient` 和合成 JPEG。改行为就补测试；部署脚本会在 VM 上先跑测试，失败即回滚。
- 推测方法有两份：`src/yuuyake/forecast/`（为准）和 `web/js/glow.js`、`point.js`（点地图推测用）。改方法、取点或 `config/forecast.toml` 时两边一起改，`tests/test_point.py` 会用 Node 逐项比对。

## 访问上游（合规底线）

- 只采集 [camera-sources.md](docs/research/camera-sources.md) 里已核对条款、标为可用的源。新增源先把条款、限速要求、署名方式写进该文档。
- 所有请求经过 `HttpClient` 的全局限速：实时 ≤ 4 次/秒，补采 ≤ 2 次/秒。不加绕过 CDN 缓存的查询参数，不绕过任何访问控制。
- 不抓 YouTube、Weathernews ソラカメ 等条款禁止或私有的来源。
- User-Agent 默认不含个人信息；需要联系方式时由部署方在 `collector.env` 里设置。
- 气象厅图像适用《公共データ利用規約（第1.0版）》：任何对外展示、发布的产物都要注明「出典：気象庁ホームページ」。
- 对公众发布预报前，先确认是否需要《気象業務法》第 17 条的予報業務許可（见 roadmap 文档「法律」一节）。
- Open-Meteo：免费层只限非商业，每天 10,000 次调用（每个坐标算 1 次）；对外展示注明「Weather data by Open-Meteo.com」。新增调用前先估算次数（`forecast issue --dry-run`），细节见 [forecast-data-sources.md](docs/research/forecast-data-sources.md)。
- 标注通过 VM 上已登录的 Claude Code（`claude -p`）调用，用的是项目负责人的 Claude 订阅额度，和项目负责人自己的使用共用。换模型、提高思考深度、调高 `max_utilization` 或扩大范围前先问项目负责人；不读取、不复制、不记录 Claude Code 的登录凭据，也不改用 API key。

## 公开网页

- 网页是公网公开的。页面上一律说「推测」「火烧云指数」，不说「预报」；声明这是给摄影用的趣味推测，不是天气预报、不提供气象信息；不展示原始云量等气象数值。
- 每个页面都要有三处署名：「出典：気象庁ホームページ（監視カメラ画像）」「Weather data by Open-Meteo.com」「地図：国土地理院」。
- 加广告、订阅、推送或面向更多用户推广之前，先确认予報業務許可（PLAN 阶段 6）。
- 只有登录后才能写（人工打分、相机开关）；访问密钥只在 VM 的 `/etc/yuuyake/web.env`，不打印、不进仓库、不进日志。
- 前端不引入外部 CDN 和统计脚本；新增外部请求要先更新 CSP 并写进 DESIGN「网页」。

## 数据

- 采集数据、索引、状态文件不进 Git（`data/` 已忽略）。VM 上数据在部署用户的 `~/.local/share/yuuyake`。
- `raw/` 原图只写一次、不修改；派生结果写 `derived/<模块>/`，标注写 `labels/`，都以 `(camera_id, ts_utc)` 或 `(camera_id, event_date, event)` 关联 `index/frames.sqlite`。
- 改索引表结构时提升 `store.SCHEMA_VERSION` 并写迁移，不要删库重建。
- 以后接入可能拍到人或车牌的相机时，只保留天空区域裁剪，原图及时删除。

## 部署（GCP VM）

- `ssh gcp` 可直接登录（Ubuntu，2 vCPU / 2 GB，系统盘 19 GB）。同机还跑着其他服务和 Remote Dashboard，资源要克制。
- 运行检出 `~/apps/yuuyake/app`，部署脚本 `~/apps/yuuyake/bin/deploy.sh`；只部署已推送的版本（或用 `--from` 指定 bundle），不要直接改运行检出里的文件。
- `deploy/systemd/` 是单元文件的唯一来源（模板，`@USER@` / `@GROUP@` / `@HOME@` 由部署脚本按部署用户渲染），部署脚本负责同步到 `/etc/systemd/system/`。仓库里不写死 VM 用户名和路径。
- Remote Dashboard 通过 `/etc/remote-dashboard/projects.json` 登记（root 所有、0644，改完用 `sudo /usr/local/libexec/remote-dashboard-helper validate` 校验）。登记内容见 `deploy/remote-dashboard/project.json`（同样是模板）。
- 详细步骤见 [docs/OPERATIONS.md](docs/OPERATIONS.md)。

## 沟通

- 回复项目负责人一律用中文，包括进度说明、提问和总结；代码、命令、日志和报错原文保持原样。

## 文档

- 文档用中文。完成一个里程碑或一次工作结束时，更新 [docs/PROGRESS.md](docs/PROGRESS.md)（日期用绝对日期）。
- 设计改变时同步 [docs/DESIGN.md](docs/DESIGN.md) 的对应章节和「决策记录」；上游行为的新发现写进 research 文档并注明核实日期。

## Git

- 提交信息用中文或英文均可，一句话说清改了什么；不提交密钥、`.env`、数据文件。
- 仓库 `Imanity/Yuuyake` 是公开仓库：推送前确认没有个人信息、凭据或 VM 的公网地址。
