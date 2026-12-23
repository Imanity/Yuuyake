# 部署与运维

## VM 上的布局

| 路径 / 单元 | 用途 |
| --- | --- |
| `~/apps/yuuyake/app` | 运行检出（detached HEAD），由部署脚本维护，不要手改 |
| `~/apps/yuuyake/bin/deploy.sh` | 部署脚本（仓库 `deploy/bin/deploy.sh` 的副本，部署时自动更新） |
| `~/apps/yuuyake/.ops.lock` | 部署互斥锁 |
| `~/Projects/Yuuyake` | 开发检出（Dashboard 的 `sourcePath`） |
| `~/.local/share/yuuyake` | 数据：`raw/`、`index/frames.sqlite`、`state/status.json`、`derived/forecast/`、`labels/`（`vlm/` Claude 打分，`human/` 人工打分和相机开关） |
| `~/.config/yuuyake/collector.env` | 可选环境变量（User-Agent 等），模板见 `deploy/collector.env.example` |
| `yuuyake-collector.service` | 常驻采集，健康检查 `http://127.0.0.1:8790/health` |
| `yuuyake-backfill.timer` / `.service` | 每天 22:30 JST 补采最近 2 天 |
| `yuuyake-forecast.timer` / `.service` | 每天 01:00、13:00 JST 发布推测（三种方法，用 ECMWF），存到 `derived/forecast/` |
| `yuuyake-label.timer` / `.service` | 每天 23:40 JST 视觉大模型弱标签，调用 `~/.local/bin/claude`（部署用户已登录的 Claude Code，用订阅额度） |
| `yuuyake-web.service` | 网页，只监听 `127.0.0.1:8797`，健康检查 `/api/health`；nginx 在 8082 端口做 TLS 并转发 |
| `/etc/yuuyake/web.env` | 网页访问密钥 `YUUYAKE_WEB_KEY`（root 所有、0600），部署脚本首次生成，不打印 |
| `/etc/nginx/conf.d/yuuyake.conf` | 8082 端口的 nginx 配置，由 `deploy/nginx/yuuyake-web.conf` 渲染 |

VM：`ssh gcp`，Ubuntu 26.10，2 vCPU / 2 GB 内存，系统盘 19 GB（2026-12-13 剩约 11 GB），时区 UTC，Python 3.14。

## 部署

### 日常更新

代码推送到 GitHub 后，二选一：

- Remote Dashboard：Yuuyake 卡片 →「部署」，填分支、标签或完整提交号（默认 `main`）。
- SSH：`ssh gcp '~/apps/yuuyake/bin/deploy.sh main'`

部署脚本依次：取指定版本 → 跑测试 → 编译字节码 → 没有网页访问密钥时生成一个 → 同步 `deploy/systemd/` 下的单元并 `daemon-reload` → 重启采集服务和网页、确保定时器启用 → 两个健康检查各在 30 秒内通过 → 更新自身。任何一步失败都回到上一版本并重启。重启前会先清零 systemd 的启动计数，否则失败版本在等待期间被反复拉起、触发启动次数上限后，回滚的旧版本也起不来。2026-12-13 用一个启动即崩溃的版本做过回滚演练：第一次暴露了这个问题，修复后再演练通过。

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

## 预报

```sh
cd ~/apps/yuuyake/app
export YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src
python3 -m yuuyake forecast show --top 20                    # 最近一次发布：每种方法的等级
python3 -m yuuyake forecast show --event sunset              # 只看日落
python3 -m yuuyake forecast issue --dry-run                  # 估算这次发布的调用次数
python3 -m yuuyake forecast backfill --start 2026-12-12 --end 2026-12-12   # 补算历史发布
python3 -m yuuyake forecast redo --since 2026-12-12 --methods yuuyake       # 方法改版后重算（本站基线：不调用 Open-Meteo）
python3 -m yuuyake forecast redo --since 2026-12-12 --dry-run              # 补上全部方法要多少次调用
python3 -m yuuyake forecast evaluate --lead day-ahead        # 有标签后：各方法的成绩
tail -5 ~/.local/share/yuuyake/derived/forecast/usage.jsonl  # Open-Meteo 用量账本
journalctl -u yuuyake-forecast -n 30 --no-pager
```

- Open-Meteo 免费层每天 10,000 次调用（按 IP 计，按 UTC 日重置）。一次发布约 1,840 次（ECMWF 约 1,790、气溶胶 50），每天两次约 3,670 次，所以**补算、重做每天最多两次发布**。
- `backfill`、`redo`、带 `--at` 的 `issue` 会先查用量账本：今天已用 + 这次 + 当天剩下的定时发布超过 `daily_budget`（`config/forecast.toml`，默认 9,000）就跳过并以退出码 2 结束，第二天再跑同一条命令会接着做。定时发布本身不受这个限制。
- 每分钟的额度按响应头节流；遇到「每小时 / 每天额度用完」的 429 直接报错，不在原地等。
- `redo` 不覆盖原存档，结果写成同目录的 `<发布时刻>.redo.json.gz`；网页和 `evaluate` 同一发布时刻只用一份（重做的优先）。本站基线改版时直接用存档里的输入重算，不调用 Open-Meteo，另外两种方法的结果原样保留。
- 免费层只限非商业用途。如果以后对外提供带订阅或广告的服务，要先换付费套餐或自建 Open-Meteo。对外展示要注明「Weather data by Open-Meteo.com」。
- 某个模式最新一次运行取不到时，自动退回上一个周期；`forecast show` 和存档里的 `models` 一栏写着实际用的是哪一次运行。全部失败时单元退出码为 1，Dashboard 上会显示失败。
- 2026-12-22 起不再用 MSM。要再和它比较时：复制一份 `config/forecast.toml`，`models` 加上 `"jma_msm"`，用 `YUUYAKE_DATA_DIR` 指到单独的目录，再跑 `forecast backfill --forecast-config <那份配置>`，不要写进线上存档。两个模型一次发布约 3,570 次，用量账本也是分开的，要自己留出线上当天的约 3,670 次。

## 标注

标注用 VM 上部署用户已登录的 Claude Code（`~/.local/bin/claude`，Claude Pro 订阅），不需要 API key，也不需要另装 SDK。模型和各项上限在 `config/labeling.toml`。

```sh
cd ~/apps/yuuyake/app
export YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src PATH=~/.local/bin:$PATH
python3 -m yuuyake label run --dry-run                       # 最近 3 天待标的事件数（不调用 Claude）
python3 -m yuuyake label run --date 2026-12-12 --limit 5     # 手动试跑几个
python3 -m yuuyake label show --date 2026-12-12              # 某天的等级分布、手册版本和最亮的事件
python3 -m yuuyake label profile --dry-run                   # 还没有相机档案的相机（不调用 Claude）
python3 -m yuuyake label profile                             # 建相机档案：每台一次调用、3 帧，约 91 次
python3 -m yuuyake label profile --camera jma_volcam:31602 --redo   # 相机转动或变焦后重做
python3 -m yuuyake label profiles                            # 档案一览、哪些相机不参与准确度统计
python3 -m yuuyake label run --date 2026-12-17 --relabel     # 用当前手册重标某天（旧标签保留；占订阅额度，先问项目负责人）
~/.local/bin/claude auth status                              # 登录状态和到期时间
journalctl -u yuuyake-label -n 30 --no-pager
```

- 订阅额度和你自己用 Claude 共用。5 小时或 7 天窗口的占用达到 0.8 时，本轮自动停下，剩下的事件下一轮再标。想多留余量就调低 `max_utilization`。
- 每轮回看最近 3 天。停得更久时，要在原图删除（30 天）前用 `label run --date ...` 手动补。
- 标签在 `labels/vlm/<日期>.jsonl`，每行一个事件；失败的事件不落盘，下一轮自动重试。
- Claude Code 的登录有到期时间（`claude auth status` 里的 `loginExpiresAt`）。过期后单元会连续失败，在 Dashboard 上显示；在 VM 上重新 `claude auth login` 即可。

## 网页

公开地址 `https://<VM 地址>:8082/`（GCP 防火墙已放行 8082）。页面、接口和登录的设计见 DESIGN「网页」。

### 首次上线（一次性，需要 sudo；已于 2026-12-13 完成）

1. 部署两次。VM 上的旧部署脚本不认识新单元，第一次部署时会先把自己更新；第二次才会生成访问密钥、安装并启动 `yuuyake-web`：

   ```sh
   ~/apps/yuuyake/bin/deploy.sh main && ~/apps/yuuyake/bin/deploy.sh main
   ```

2. 装 nginx 配置，证书沿用 8081 端口那张 IP 证书。它是短期证书，certbot 定时器每天检查两次，续期钩子 `/etc/letsencrypt/renewal-hooks/deploy/remote-dashboard` 会 `nginx -t` 后重载 nginx，8082 随之换上新证书：

   ```sh
   sudo grep -h 'ssl_certificate ' /etc/nginx/conf.d/*.conf      # 找到 8081 用的 /etc/letsencrypt/live/<证书名>
   CERT_DIR=/etc/letsencrypt/live/<证书名>
   sed "s|@CERT_DIR@|$CERT_DIR|" ~/apps/yuuyake/app/deploy/nginx/yuuyake-web.conf | sudo tee /etc/nginx/conf.d/yuuyake.conf > /dev/null
   sudo nginx -t && sudo systemctl reload nginx
   ```

3. 在 Remote Dashboard 的登记里加上 `yuuyake-web.service`（与仓库的 `deploy/remote-dashboard/project.json` 对齐，做法同上文「接入 Remote Dashboard」，改完 `validate`）。
4. 项目负责人查看访问密钥：`sudo cat /etc/yuuyake/web.env`，在网页右上角「登录」输入一次，这个浏览器一年内有效。

### 日常

- 状态和日志：`systemctl status yuuyake-web`、`journalctl -u yuuyake-web -n 50`；访问日志在 `/var/log/nginx/yuuyake.access.log`。
- 检查：`curl -s http://127.0.0.1:8797/api/health`（本机），`curl -sI https://<VM 地址>:8082/`（外部）。
- 换密钥：`sudo rm /etc/yuuyake/web.env` 后再部署一次；所有已登录的浏览器都要重新登录。
- 人工打分和相机开关写在 `labels/human/`，和其他标签一样永久保留。
- 内存：起步约 40 MB，推测存档缓存每年约增 50 MB（单元里 `MemoryMax=250M`）。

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

### 保留策略

- 原图只保留最近 30 个 JST 日期（`config/collector.toml` 的 `[retention] raw_days`）。常驻采集器在启动时和每天 JST 零点后的第一轮自动删除过期日期目录，日志里有一条 `retention: removed …`。
- 索引、`derived/`（火烧云指数打分）、`labels/`（标注）永久保留。
- 手动查看或执行：

```sh
cd ~/apps/yuuyake/app
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake collect prune --dry-run   # 只统计
YUUYAKE_DATA_DIR=~/.local/share/yuuyake PYTHONPATH=src python3 -m yuuyake collect prune             # 删除
```

`/status` 的 `last_purge` 一栏是最近一次执行的结果。

### 估算（2026-12-13，窗口 −20/+15 分钟、原图保留 30 天）

依据：

- 帧大小：用 12/12 全部 91 台相机窗口的抽样（每 10 分钟一个点，只发 HEAD 请求），取落在 −20/+15 分钟内的 680 个点。
  - 其中 623 帧存在，占 92%，其余是上游本来就缺的帧；
  - 均值 18.5 KB，中位数 16.0 KB，P90 28.5 KB；日出窗口均值 19.4 KB，日落 17.6 KB；
  - 按 ext4 的 4 KB 块向上取整后，每帧实占 20.5 KB。
- 索引：实测每行约 560 B（含主键和事件索引）。

| 项目 | 数值 |
| --- | --- |
| 每天应有帧数 | 3,193（91 台 × 2 个窗口 × 17–18 帧） |
| 每天实得帧数 | 约 2,940（按 92% 存在率） |
| 原图每天新增 | 约 60 MB |
| **原图稳态（30 天）** | **约 1.8 GB**，保留满 30 天后不再增长；画面内容随季节变化，按 1.5–2.4 GB 准备 |
| 索引每年新增 | 约 0.6 GB（永久保留，线性增长） |
| 火烧云指数打分（以后） | 每年约 0.1 GB 以内：即使按帧打分，每年约 107 万行 × 约 100 B |
| **运行一年后合计** | **约 2.5 GB** |
| 运行五年后合计 | 约 5.5 GB（原图 1.8 + 索引 3 + 打分 0.5） |
| 系统盘剩余 | 10.8 GB；扣掉 2 GB 保护线，可用约 8.8 GB |

结论：**系统盘不用扩容**，按现在的增长速度约 10 年才会碰到保护线。原图的稳态在第一个月内就会达到；之后只有索引和打分结果缓慢增长。

用实测数据重新估算：`python -m yuuyake collect stats`，看 `projection` 一栏：

- `raw_steady_state_gb`：原图稳态；
- `index_growth_gb_per_year`：索引每年增长；
- `first_year_total_gb`：运行一年后合计。

累积满 1,000 帧后，帧大小改用实测值；索引要满 1 万帧。

### 如果以后要长期保存原图

如果以后需要更久的原图（例如重新训练打分模型），有两个做法：

- 在保留策略删除前，把日期目录同步到 GCS：70 GB 一年约每月 $1.6，以官方计算器为准；
- 或者在 `derived/` 里只保留天空区域的小尺寸裁剪：每帧约 3 KB 时，一年约 3 GB。

## 故障处理

| 现象 | 排查 |
| --- | --- |
| Dashboard 健康检查红，提示「磁盘剩余…暂停写入」 | 采集已暂停（不会写满系统盘）。先看保留策略有没有在执行（`/status` 的 `last_purge`、日志里的 `retention`），再看是不是同机其他服务占满了盘；腾出空间后服务会在下一轮自动恢复 |
| `yuuyake-forecast` 失败，日志里有 `HTTP 429` | 当天或这一小时的 Open-Meteo 额度用完（多半是手动补算、重做太多），看 `usage.jsonl`，等到 UTC 零点（或下一个小时）后重试 |
| `yuuyake-forecast` 日志里有 `unavailable` | 某个模式的最新运行还没进 Single Runs 存档，已自动退回上一次；持续出现说明该模式断更，看 Open-Meteo 的 Model Updates 页 |
| `yuuyake-label` 失败，日志里有 `consecutive failures` | 先看 `claude auth status` 是否还登录着；`claude CLI not found` 说明 `~/.local/bin/claude` 不在了；其他错误看日志里每个事件的报错 |
| `yuuyake-label` 日志里有 `usage limit` 或 `utilization` | 订阅额度用得多，本轮提前停了，属正常；下一轮会接着标 |
| 日志出现 `retention failed` | 删除过期原图失败（权限或文件系统问题），采集不受影响；手动跑 `collect prune` 看具体报错 |
| 提示「上游连续 5 轮全部失败」 | `curl -sI https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php`；气象厅维护或改版时，看日志里的 `listing:` 错误 |
| 日志出现 `image dir changed` | 气象厅换了某台相机的图像目录：重建目录并提交 |
| 日志出现 `invalid after 3 attempts` | 列表里有但取回的是占位图，偶发可忽略；同一台持续出现说明相机停机 |
| 「采集循环停滞」 | `systemctl status yuuyake-collector`；进程卡住时 `sudo systemctl restart yuuyake-collector` |
| 部署失败 | 任务日志里会写失败步骤，脚本已回到上一版本；本地修复后重新部署 |
| 网页 502 | `yuuyake-web` 没在运行：`journalctl -u yuuyake-web -n 50` |
| 登录提示「尝试次数过多」 | 同一 IP 10 分钟内输错 5 次，等 10 分钟 |
| 打分提示「来源不正确」 | nginx 没把带端口的 Host 传过来，检查 `/etc/nginx/conf.d/yuuyake.conf` 里的 `proxy_set_header Host $http_host;` |
| 登录提示「还没有配置访问密钥」 | `/etc/yuuyake/web.env` 不在或为空：再部署一次会生成 |
| 点地图推测说「连不上 Open-Meteo」 | 请求由访客的浏览器直接发出，和 VM 无关：检查访客的网络、拦截插件，以及 CSP 的 `connect-src` |
| 点地图推测说「免费额度用完了」 | 是访客自己 IP 的额度（每分钟 600、每天 10,000 次），过一会儿再试；不影响定时发布 |
| 地图没有底图 | 浏览器到国土地理院瓦片的请求被拦截；检查 CSP 的 `img-src` 和网络 |
