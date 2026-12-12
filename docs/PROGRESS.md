# 进度

最新在上。每次工作结束或完成一个里程碑时追加一条，日期用绝对日期（JST）。

## 当前状态

- 阶段 0（数据采集）进行中：气象厅火山监视相机采集器已在 GCP VM 上运行，Remote Dashboard 可监控（项目 `yuuyake`）。
- 代码只在本地提交，尚未推送到 GitHub；VM 上的版本是用 git bundle 部署的。推送后 Dashboard 的「部署」按钮才能用。
- **硬盘**：一年约 60–80 GB，系统盘约 2027 年 1 月底写到 2 GB 保护线，到时采集会自动暂停。需要在那之前选定扩容方案（见 OPERATIONS「硬盘占用」）。
- 下一步见 [PLAN.md](PLAN.md) 阶段 0 未勾选项，优先级：存储方案 → 预报存档 → 朝向复核。

## 2026-12-13

- 初始化仓库结构（`src/yuuyake` 包、`config/`、`deploy/`、`tests/`、`docs/`），写 AGENTS.md 与规划、设计、运维、调研文档。
- 从气象厅重建相机目录 `config/cameras/jma_volcam.json`：95 台，91 台有图；全部每 2 分钟一帧，秒位每台基本固定（52 台 `01`、22 台 `00`）。
- 12/12 的目视朝向核实写入 `jma_volcam_overrides.json`：朝西已确认 5 台、较可能 3 台；朝东已确认 4 台、较可能 3 台；3 台待复核。
- 实现采集器：日出（−60/+40 分钟）与日落（−40/+60 分钟）窗口内每分钟轮询，按相机页列表下载新帧；占位图识别；SQLite 索引；补采；`/health` 与 `/status`；systemd 单元、部署脚本、Remote Dashboard 登记。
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
