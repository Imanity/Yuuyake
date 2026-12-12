# 进度

最新在上。每次工作结束或完成一个里程碑时追加一条，日期用绝对日期（JST）。

## 当前状态

- 阶段 0（数据采集）进行中：气象厅火山监视相机采集器已在 GCP VM 上运行，Remote Dashboard 可监控（项目 `yuuyake`）。
- 代码在 GitHub `Imanity/Yuuyake` 的 main 分支，VM 从 GitHub 部署，Dashboard 的「部署」按钮可用。
- **硬盘**：窗口 −20/+15 分钟、原图保留 30 天后，一年后合计约 2.5 GB，系统盘不用扩容（见 OPERATIONS「硬盘占用」）。
- 预报：每天 01:00、13:00 JST 发布基线预报 v0（MSM / ECMWF 分层云量 + 日光路径），永久存档。
- 标注：每天 23:40 JST 用 Haiku 5.5 给最近 3 天未标注的事件打分（VM 上的 Claude Code，Claude Pro 订阅）。原图第一批在 2027-01-11 删除，标注必须每天跟上。
- 下一步见 [PLAN.md](PLAN.md)「关键路径」：抽查 Haiku 标签 → 人工金标准 → 第一版标定层。

## 2026-12-13（三）：开始做预测

- 核实预报数据源（见 [research/forecast-data-sources.md](research/forecast-data-sources.md)）：
  - Open-Meteo Single Runs API 能按起报时刻取回分层云量的历史运行（2026-04 起）；
  - Previous Runs API 只有总云量；
  - 计费按坐标点数；
  - 实测各模式起报到可取的延迟。
  - 结论：预报数据可以事后补取，**瓶颈是标签**，而原图第一批在 2027-01-11 删除。
- PLAN 增加「怎样算『最准』」：评价单元、标签、指标、必须超过的对照、关键路径。
- 新增 `forecast` 模块：
  - 按「发布时刻 − 发布延迟」选运行，实时和补算一致；
  - 沿太阳方向 6 个点取分层云量，基线指数 v0，多模式集合；
  - 永久存档；`forecast issue / backfill / show / evaluate`。
  - 本地实测 3 台相机：GFS 最新运行在 Single Runs 里还查不到，自动退回上一次。
  - 当天按项目负责人决定只保留 MSM 和 ECMWF：一次发布约 1,700 次调用，每天约 3,400 次。
- 新增 `labeling.vlm`：
  - 每个事件取 6 帧，按标注手册打 0–4 级，JSON Schema 约束输出，永久存档；
  - 最初按 Message Batches API 写，当天按项目负责人决定改为：经 VM 上已登录的 Claude Code（Claude Pro 订阅）调用 Haiku 5.5，一次一个事件，不用 API key；
  - 每次调用后读回订阅 5 小时和 7 天窗口的占用，达到 0.8 就停，给项目负责人自己的使用留余量。
- 部署：新增 `yuuyake-forecast` 和 `yuuyake-label` 两组定时单元，部署脚本和 Dashboard 登记同步更新。
- 测试 69 个。

## 2026-12-13（续）

- 采集窗口缩短：日出、日落都改为前 20 分钟到后 15 分钟（原来是日出 −60/+40、日落 −40/+60），每天应有帧数从 9,101 降到 3,193。
- 原图保留 30 天：
  - 采集器每天自动删除过期日期目录；
  - 索引表升到 schema v2，新增 `purged_utc` 列，删除原图时只做标记、不删行，旧库自动迁移；
  - 新增 `collect prune [--dry-run]`。
- 重新估算硬盘：原图稳态约 1.8 GB，索引每年约 0.6 GB，一年后合计约 2.5 GB，系统盘不用扩容。
- 12/12 两台相机的测试数据是按旧窗口补采的，那两个窗口的 `windows` 记录仍是旧的起止和应有帧数（50）。数据量很小，留着不影响。
- 测试增加到 42 个（保留策略、旧库迁移）。
- 讨论后决定：索引暂时永久保留（每年约 0.6 GB），等打分阶段能自带每帧的缺测、冻结信息后，再改为随原图删除。理由见 DESIGN「保留策略」。
- 首次推送到 GitHub（公开仓库），VM 改为从 GitHub 部署。

## 2026-12-13

- 初始化仓库结构（`src/yuuyake` 包、`config/`、`deploy/`、`tests/`、`docs/`），写 AGENTS.md 与规划、设计、运维、调研文档。
- 从气象厅重建相机目录 `config/cameras/jma_volcam.json`：95 台，91 台有图；全部每 2 分钟一帧，秒位每台基本固定（52 台 `01`、22 台 `00`）。
- 12/12 的目视朝向核实写入 `jma_volcam_overrides.json`：朝西已确认 5 台、较可能 3 台；朝东已确认 4 台、较可能 3 台；3 台待复核。
- 实现采集器：日出（−60/+40 分钟）与日落（−40/+60 分钟）窗口内每分钟轮询（同日缩短为 −20/+15），按相机页列表下载新帧；占位图识别；SQLite 索引；补采；`/health` 与 `/status`；systemd 单元、部署脚本、Remote Dashboard 登记。
- 测试 39 个（不访问网络），本地 unittest 与 pytest 均通过。
- 上游新发现：
  - 不存在的帧返回 HTTP 200 + 178 字节 PNG 占位图，不是 404；
  - 相机页与图片经 CloudFront 缓存 `max-age=600`；
  - 画面叠加的拍摄时刻比文件名早几秒。
- 部署到 GCP VM（e2-small，asia-northeast1-b）：
  - `yuuyake-collector.service` 常驻运行，`yuuyake-backfill.timer` 每天 22:30 JST 补采；
  - 登记进 Remote Dashboard，修改前已备份 `projects.json`，helper 校验通过；Dashboard 显示服务 running、健康检查 200、版本号和补采定时器。
- 回滚演练：用一个启动即崩溃的版本部署。
  - 第一次演练发现：systemd 启动次数上限会挡住回滚后的旧版本，服务停了约 1 分钟，已手动恢复；
  - 修复后（重启前先 `reset-failed`）再演练，自动回滚成功。
- 在 VM 上用真实上游补采 12/12 两台相机的日落窗口：107 次请求、53 秒取回 93 帧，另有 7 帧上游本来就缺。画面、太阳高度角均正常。
- 硬盘估算：对 12/12 全部窗口抽样 1,917 个点，帧均值 19.6 KB，一年约 67 GB（按 60–80 GB 准备），见 OPERATIONS「硬盘占用」。

## 2026-12-12

- 调研 Skyglow 与 sunsetglow 两个开源模型，整理日本预测路线和相机 + CV 标注方案（见 `docs/research/`）。
- 调研日本公开相机源，选定气象厅火山监视相机为主力，海上保安厅灯台相机、静冈县富士山相机为备选。
