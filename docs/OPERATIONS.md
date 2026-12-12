# 部署与运维

## VM 上的布局

| 路径 / 单元 | 用途 |
| --- | --- |
| `~/apps/yuuyake/app` | 运行检出（detached HEAD），由部署脚本维护，不要手改 |
| `~/apps/yuuyake/bin/deploy.sh` | 部署脚本（仓库 `deploy/bin/deploy.sh` 的副本，部署时自动更新） |
| `~/apps/yuuyake/.ops.lock` | 部署互斥锁 |
| `~/Projects/Yuuyake` | 开发检出（Dashboard 的 `sourcePath`） |
| `~/.local/share/yuuyake` | 数据：`raw/`、`index/frames.sqlite`、`state/status.json` |
| `~/.config/yuuyake/collector.env` | 可选环境变量（User-Agent 等），模板见 `deploy/collector.env.example` |
| `yuuyake-collector.service` | 常驻采集，健康检查 `http://127.0.0.1:8790/health` |
| `yuuyake-backfill.timer` / `.service` | 每天 22:30 JST 补采最近 2 天 |

VM：`ssh gcp`，Ubuntu 26.10，2 vCPU / 2 GB 内存，系统盘 19 GB（2026-12-13 剩约 11 GB），时区 UTC，Python 3.14。

## 部署

### 日常更新

代码推送到 GitHub 后，二选一：

- Remote Dashboard：Yuuyake 卡片 →「部署」，填分支、标签或完整提交号（默认 `main`）。
- SSH：`ssh gcp '~/apps/yuuyake/bin/deploy.sh main'`

部署脚本依次：取指定版本 → 跑测试 → 编译字节码 → 同步 `deploy/systemd/` 下的单元并 `daemon-reload` → 重启采集服务、确保补采定时器启用 → 30 秒内健康检查通过 → 更新自身。任何一步失败都回到上一版本并重启。重启前会先清零 systemd 的启动计数，否则失败版本在等待期间被反复拉起、触发启动次数上限后，回滚的旧版本也起不来。2026-12-13 用一个启动即崩溃的版本做过回滚演练：第一次暴露了这个问题，修复后再演练通过。

### 未推送时（或首次部署）用 bundle

本地打包后传到 VM：

```powershell
git bundle create $env:TEMP\yuuyake.bundle main
scp $env:TEMP\yuuyake.bundle gcp:/tmp/yuuyake.bundle
```

首次部署时 VM 上还没有部署脚本，先从 bundle 里取出来：

```sh
mkdir -p ~/apps/yuuyake/bin
git clone -q /tmp/yuuyake.bundle /tmp/yuuyake-src
install -m 0755 /tmp/yuuyake-src/deploy/bin/deploy.sh ~/apps/yuuyake/bin/deploy.sh
rm -rf /tmp/yuuyake-src
~/apps/yuuyake/bin/deploy.sh main --from /tmp/yuuyake.bundle
```

之后的更新同样可以用 `--from /tmp/yuuyake.bundle`。运行检出的 `origin` 固定为 `https://github.com/Imanity/Yuuyake.git`；代码推送到 GitHub 后，Dashboard 的部署按钮直接可用。

### 接入 Remote Dashboard

一次性操作（已于 2026-12-13 完成）：

```sh
sudo cp /etc/remote-dashboard/projects.json /etc/remote-dashboard/projects.before-yuuyake-$(date -u +%Y%m%dT%H%M%SZ).json
sudoedit /etc/remote-dashboard/projects.json      # 把 deploy/remote-dashboard/project.json 加进 projects 数组，@USER@ / @HOME@ 换成部署用户和家目录
sudo chown root:root /etc/remote-dashboard/projects.json && sudo chmod 0644 /etc/remote-dashboard/projects.json
sudo /usr/local/libexec/remote-dashboard-helper validate
```

5–10 秒后 Dashboard 出现 Yuuyake 卡片：主服务状态、CPU / 内存、健康检查、日志（主服务和补采单元）、重启和部署按钮。补采定时器显示下次运行时间，oneshot 显示最近几次运行耗时。

## 日常检查

```sh
curl -s http://127.0.0.1:8790/health                       # {"ok": true, ...}
cd ~/apps/yuuyake/app && PYTHONPATH=src python3 -m yuuyake status    # 完整状态
journalctl -u yuuyake-collector -n 50 --no-pager
journalctl -u yuuyake-backfill -n 50 --no-pager
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake collect stats
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake windows | head
```

`collect stats` 的 `coverage` 一栏是最近各天的窗口覆盖率（实得帧 / 应有帧）。正在进行中的窗口会拉低当天的数字，看前一天的更准。

## 手动补采

```sh
cd ~/apps/yuuyake/app
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake collect backfill --days 3
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake collect backfill --date 2026-12-10 --camera 31401
```

上游大约只保留一周，停机超过一周的缺口补不回来。补采按 URL 猜秒位，未命中也算请求，只在需要时运行。

## 修改配置

- 窗口、频率、限速、相机白名单：改仓库里的 `config/collector.toml`，推送后部署。
- 只在 VM 上临时改：复制一份到 `~/.config/yuuyake/collector.toml`，在 `collector.env` 里设 `YUUYAKE_CONFIG`，然后 `sudo systemctl restart yuuyake-collector`。
- 停用某台相机：在 `config/cameras/jma_volcam_overrides.json` 里给它加 `"enabled": false`。
- 重建相机目录（气象厅增减相机、换图像目录时）：`python -m yuuyake catalog build-jma`，检查 diff 后提交。

## 硬盘占用

### 估算（2026-12-13）

依据：

- 对 12/12 全部 91 台相机的日出、日落窗口每 10 分钟取一个点，共 1,917 个点（只发 HEAD 请求）。其中 1,749 帧存在，占 91%；其余是上游本来就缺的帧。
- 帧大小：均值 19.6 KB，中位数 16.7 KB，P10–P90 为 11.0–30.8 KB，最大 81 KB。
  - 日出窗口略大，均值 20.8 KB；日落窗口均值 18.4 KB。天黑时的帧反而更大（噪点多）。
  - 各相机之间差别明显：最小 6.4 KB，最大 53 KB。
- 按 ext4 的 4 KB 块向上取整后，每帧实占 21.6 KB；SQLite 索引每帧约 0.5 KB。

| 项目 | 数值 |
| --- | --- |
| 每天应有帧数 | 9,101（91 台 × 2 个窗口 × 约 50 帧） |
| 每天实得帧数 | 约 8,300（按 91% 存在率） |
| 每天占用 | 约 183 MB（上限 200 MB） |
| **一年占用** | **约 67 GB**（上限 73 GB） |
| 系统盘剩余 | 10.8 GB；扣掉 2 GB 保护线，可用约 8.8 GB |
| 写到保护线 | **约 48 天后，即 2027 年 1 月底前后** |

需要注意的几点：

- 只有 12 月的样本。夏天的雾霾、植被、积雪等画面内容会让帧大小变化，粗估 ±20%，所以一年按 **60–80 GB** 准备。
- 窗口按分钟定义，每天应有帧数不随季节变化。
- 每晚的补采会补回前一天停机造成的缺口。今晚（12/13 22:30 JST）第一次运行时会把 12/12 整天都补回来，约 180 MB。
- 磁盘剩余低于 2 GB 时，采集器会暂停写入，健康检查转为失败，不会把系统盘写满影响同机的其他服务。

用实测数据重新估算：`python -m yuuyake collect stats`，看 `projection.per_year_gb` 一项。

### 方案

| 方案 | 做法 | 优点 | 缺点 |
| --- | --- | --- | --- |
| A. 扩容系统盘 | GCP 控制台把系统盘扩到约 100 GB，再在 VM 内扩展分区和文件系统（可在线完成） | 最简单，不用改配置 | 数据和系统在同一块盘上 |
| B. 单独挂数据盘（推荐） | 新建一块 100 GB 盘，挂载到 `~/.local/share/yuuyake` | 与系统盘隔离，可以单独快照、扩容，也能迁到别的机器 | 要多做一次挂载配置（写进 fstab） |
| C. 外迁到对象存储 | VM 上只保留最近 30 天（约 5.5 GB），更早的按日期目录同步到 GCS 后删除 | 存储费最低 | 要写同步任务；下游训练需要从 GCS 拉数据 |
| D. 少采 | 只采朝东、朝西、非火口近景的相机（约 38 台） | 一年约 28 GB | 不推荐：上游只保留一周，没采到的以后补不回来 |

成本量级（2026-12 查到的公开报价，以 GCP 官方计算器为准）：

- 东京区 pd-balanced 约 $0.13/GB/月，100 GB 约每月 $13；pd-standard 更便宜。
- GCS 东京单区 Standard 约 $0.023/GB/月，70 GB 约每月 $1.6。

## 故障处理

| 现象 | 排查 |
| --- | --- |
| Dashboard 健康检查红，提示「磁盘剩余…暂停写入」 | 采集已暂停（不会写满系统盘）。清理或扩盘后服务会在下一轮自动恢复 |
| 提示「上游连续 5 轮全部失败」 | `curl -sI https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php`；气象厅维护或改版时，看日志里的 `listing:` 错误 |
| 日志出现 `image dir changed` | 气象厅换了某台相机的图像目录：重建目录并提交 |
| 日志出现 `invalid after 3 attempts` | 列表里有但取回的是占位图，偶发可忽略；同一台持续出现说明相机停机 |
| 「采集循环停滞」 | `systemctl status yuuyake-collector`；进程卡住时 `sudo systemctl restart yuuyake-collector` |
| 部署失败 | 任务日志里会写失败步骤，脚本已回到上一版本；本地修复后重新部署 |
