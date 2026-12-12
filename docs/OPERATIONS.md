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

部署脚本依次：取指定版本 → 跑测试 → 编译字节码 → 同步 `deploy/systemd/` 下的单元并 `daemon-reload` → 重启采集服务、确保补采定时器启用 → 30 秒内健康检查通过 → 更新自身。任何一步失败都回到上一版本并重启。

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

（见下一节的估算；本节在部署后按实测数据更新。）

## 故障处理

| 现象 | 排查 |
| --- | --- |
| Dashboard 健康检查红，提示「磁盘剩余…暂停写入」 | 采集已暂停（不会写满系统盘）。清理或扩盘后服务会在下一轮自动恢复 |
| 提示「上游连续 5 轮全部失败」 | `curl -sI https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php`；气象厅维护或改版时，看日志里的 `listing:` 错误 |
| 日志出现 `image dir changed` | 气象厅换了某台相机的图像目录：重建目录并提交 |
| 日志出现 `invalid after 3 attempts` | 列表里有但取回的是占位图，偶发可忽略；同一台持续出现说明相机停机 |
| 「采集循环停滞」 | `systemctl status yuuyake-collector`；进程卡住时 `sudo systemctl restart yuuyake-collector` |
| 部署失败 | 任务日志里会写失败步骤，脚本已回到上一版本；本地修复后重新部署 |
