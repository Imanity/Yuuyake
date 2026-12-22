# 预报数据源核实记录

2026-12-13 实际调用核实，结论直接决定「预报存档」怎么做。路线见 [japan-forecast-roadmap.md](japan-forecast-roadmap.md)，实现见 [DESIGN.md](../DESIGN.md#预报)。

## 结论

1. **分层云量的历史预报可以事后补取，不必抢着自己存。** Open-Meteo 的 Single Runs API 能按起报时刻取回任意一次模式运行。大多数模式从 2026-04-02 起有存档，低 / 中 / 高云量都有。
2. Previous Runs API 的 `_previous_dayN` 变量**只有总云量**，没有分层云量，不能用来做火烧云特征。文档说 JMA 从 2018 年起有数据，但实测 2018-06-01 的 `cloud_cover_previous_day1` 全是空值。
3. 所以本项目的「预报存档」= **每天两次按固定规则发布基线预报，并把用到的输入和输出永久存下来**（只有基线时实测每次约 24 KB；2026-12-13 加了两个对照组后约 26 KB，一年约 19 MB）。这既是诚实回测的记录，也是对第三方存档的保险。12/12 起有相机标签的日子，都能用 Single Runs API 按同一规则补算。
4. 京都大学生存圈研究所的 MSM 存档是「面向教育研究机构的再分发」，个人项目不在范围内，不使用。
5. 向日葵卫星数据：NOAA 在 AWS 上的公开桶有 2015 年 7 月以来的全圆盘存档，可以事后取，同样不必自己存。注意 2025-10-11 起 NOAA 曾中断接收数据，后来恢复，那段缺口是否补齐未确认。
6. ECMWF 开放数据：官方门户只保留最近 2–4 天，但 AWS、Azure、GCP 上的镜像保留得长得多。CC BY 4.0。

## Open-Meteo 细节

- **浏览器可以直接调用**：Single Runs 和 Air Quality 两个接口都返回 `access-control-allow-origin: *`，`X-RateLimit-*` 响应头也对脚本可见（2026-12-22 核实）。额度按访客的 IP 计。网页的点地图推测用的就是这种方式。

| 项目 | 核实结果 |
| --- | --- |
| Forecast API | 实时；`models=` 可一次取多个模式；`start_hour` / `end_hour` 可裁剪时段；支持 POST |
| Single Runs API | `run=YYYY-MM-DDTHH:MM`（UTC 起报时刻）；**不接受 `start_hour`**，用 `forecast_hours` 从起报时刻往后数；每个模式每 3 小时最多存一次运行 |
| Previous Runs API | `_previous_day1` = 有效时刻前 24 小时的那次预报；**只有总云量** |
| Historical Forecast API | 拼接各次运行的前几个小时，接近分析场，不是真实时效的预报；JMA MSM 2025-01-10 的分层云量一整天都是 0，可疑，不使用 |
| 计费 | 每个坐标算 1 次调用（实测 3 个坐标 `X-RateLimit-Cost: 3.0`）；变量超过 10 个按比例多计（15 个算 1.5 次），时长超过 2 周也会多计 |
| 响应头 | `X-RateLimit-*` 只反映每分钟的窗口；每小时、每天的额度用完时返回 429，`reason` 里写明 Hourly / Daily（2026-12-13 核实） |
| Air Quality API | CAMS 气溶胶光学厚度 `aerosol_optical_depth`，同样可以一次多个坐标，每个坐标 1 次；不是单次运行，补算时拿到的是后来的分析和预报 |
| 免费层限额 | 每分钟 600、每小时 5,000、每天 10,000、每月 300,000 次；按 IP 计 |
| 用途限制 | 免费层只限非商业。有订阅或广告的网站、应用属于商业，要买付费套餐（Standard 档不含 Single Runs，要 Professional） |
| 许可 | 数据 CC BY 4.0，对外展示要注明来源并说明改动；服务端代码 AGPLv3，可自建 |
| 模式元数据 | `https://api.open-meteo.com/data/<模型目录>/static/meta.json` 给出最近一次的起报和可取时刻 |

### 各模式的起报与可取时刻（2026-12-12 实测）

| 模式 | `models=` | 元数据目录 | 起报 → 可取 | 起报间隔 | 本项目取的保守延迟 |
| --- | --- | --- | --- | --- | --- |
| 气象厅 MSM 5 km | `jma_msm` | `jma_msm` | 15:00 → 18:30 UTC，约 3.5 小时 | 3 小时 | 4 小时 |
| ECMWF IFS 9 km | `ecmwf_ifs` | `ecmwf_ifs` | 12:00 → 18:28，约 6.5 小时 | 6 小时 | 7 小时 |
| ECMWF IFS 0.25° | `ecmwf_ifs025` | `ecmwf_ifs025` | 00:00 → 08:16，约 8.3 小时（2026-12-13） | 6 小时 | 9 小时（两个发布时刻选到的运行和 9 km 版相同） |
| NCEP GFS | `gfs_seamless` | `ncep_gfs013` | 06:00 → 11:28，约 5.5 小时 | 6 小时 | 不使用 |
| DWD ICON 全球 | `icon_seamless` | 未找到 | —— | 6 小时 | 不使用 |
| ECMWF AIFS | `ecmwf_aifs025_single` | 同名 | 12:00 → 17:37 | 6 小时 | 暂未使用 |
| 气象厅 GSM | `jma_gsm` | 同名 | 06:00 → 15:32 | 6 小时 | 暂未使用（0.5°，太粗） |

另外，Single Runs 存档比 Forecast API 晚到：12/12 12 UTC 的 GFS 在 20:22 UTC 时 Forecast API 早已可取，Single Runs 还返回「No data is available」。所以发布时如果最新一次运行取不到，就退回上一个周期，并在存档里记下实际用的是哪一次。

2026-12-22 补充（同一天起线上不再用 MSM，见 [analysis-2026-12-22.md](analysis-2026-12-22.md)）：

- MSM 在 Single Runs 里比 4 小时的保守延迟还晚一点：起报后 4.0 小时取不到，4.25 小时可以取到（实测一次）。所以 12/13 以来取到 MSM 的每次实时发布，用的都是再早 3 小时的那次运行。
- MSM 的历史运行保留得很久：2026-10-01 的运行仍能取回。
- 12/20 16 UTC 的发布，MSM 最新两次运行都返回「The requested model run is not available」，整组缺失；ECMWF 正常。

### 云量的含义

- JMA MSM 的低 / 中 / 高云量是模式原生的（低云 3 km 以下，中云 3–8 km，高云 8 km 以上）。
- JMA 模式的**气压层**云量是 Open-Meteo 用相对湿度反推的（Sundqvist 1989），和上面的分层云量不一定一致。sunsetglow 式（截面光线追踪）要用它；本站基线和 Skyglow 式只用分层云量。

### 各模式在 Single Runs API 里有哪些变量（2026-12-13 实测）

| 变量 | jma_msm | ecmwf_ifs（9 km） | ecmwf_ifs025 |
| --- | --- | --- | --- |
| 低 / 中 / 高 / 总云量 | 有 | 有 | 有 |
| 湿度、降水 | 有 | 有 | 有 |
| 能见度、边界层高度 | **空** | 有 | 未用 |
| 气压层云量 | 1000、925、850、700、600、500、400、300 hPa 有；975、950、900、800、250、200、150 hPa 为空 | **全空** | 1000–200 hPa 有 |
| 500 hPa 温度、位势高度 | 有 | 空 | 有 |

所以「ECMWF」这个气象模型的气压层从 `ecmwf_ifs025` 取，近处分层云量仍用 9 km 版。

MSM 的范围是北纬 22.4–47.6°、东经 120–150°（2026-12-13 用单点请求核实：边界上有值，外面 0.1° 就报错）。**一个请求里只要有一个点在范围外，整个请求返回 400「No data is available for this location」**。sunsetglow 式的截面要往太阳方向走 700 km，北海道东部、南方离岛的相机会出界，所以范围外的点不请求，当缺测处理（`ModelSpec.bounds`）。
- 同一地点各模式差别很大：12/13 日出富士山一带，GFS 给出沿途低云 100%，MSM 只有 0–43%。这正是多模式集合和标定层要解决的问题。

## 本项目的调用量

一次发布覆盖之后 24 小时内的 182 个事件，三种方法共用取点（分组见 DESIGN「一次发布」）。2026-12-13 用 `forecast issue --dry-run` 估算、本机实跑核对：

| 气象模型 | near（原生格点，8 个变量） | levels（原生格点） | far（0.5° 格点） | 合计 |
| --- | --- | --- | --- | --- |
| MSM | 412 点 | 415 点 × 1.0（10 个变量） | 910 点 × 1.0（10 个变量） | 约 1,740 |
| ECMWF（9 km + 0.25°） | 366 点 | 269 点 × 1.2（12 个变量） | 910 点 × 1.2（12 个变量） | 约 1,780 |
| 气溶胶（0.4° 去重） | | | | 50 |
| **合计** | | | | **约 3,570 次 / 次发布** |

每天发布 2 次，约 7,100 次，在每天 10,000 次以内，剩下的额度一天只够补算或重做一次。远处如果按原生格点取，要约 7,560 次 / 次发布，一天就超了。

沿革：只有本站基线时约 1,700 次 / 次发布（MSM 约 909 点、ECMWF 约 800 点）；最初还用了 GFS、ICON（合计约 3,100 次），2026-12-13 按项目负责人决定去掉。

## 视觉大模型标注（2026-12-13）

标注不走付费 API，而是经 VM 上已登录的 Claude Code（Claude Pro 订阅）调用 Haiku 5.5，不另外计费，但占用订阅额度。实测：

- `claude -p --input-format stream-json --output-format stream-json --verbose` 可以经 stdin 传入带图像块的消息；
- `--json-schema` 生效，结果在 `result` 记录的 `structured_output` 字段；
- `--setting-sources ""`、`--tools ""` 可用；`--bare` 只认 API key，不读订阅登录，不能用；
- 输出流里有 `rate_limit_event`，给出 5 小时和 7 天窗口的 `utilization`（0–1）和 `status`，据此在占用过高时停下；
- `result` 里的 `total_cost_usd` 是按标价折算的等值金额，订阅不另外计费。

## 来源

- [Open-Meteo Single Runs API](https://open-meteo.com/en/docs/single-runs-api)
- [Open-Meteo Previous Runs API](https://open-meteo.com/en/docs/previous-runs-api)
- [Open-Meteo JMA API](https://open-meteo.com/en/docs/jma-api)
- [Open-Meteo Terms](https://open-meteo.com/en/terms) / [Pricing](https://open-meteo.com/en/pricing)
- [NOAA Himawari on AWS](https://registry.opendata.aws/noaa-himawari)
- [NOAA OSPO 2025-10-28 通知（向日葵数据中断与恢复）](https://ospo.noaa.gov/data/messages/2025/10/MSG_20251028_1300.html)
- [ECMWF Open Data](https://www.ecmwf.int/en/forecasts/datasets/open-data)
- [筑波大学 GPV 工具说明（京大存档面向教育研究机构）](https://www.geoenv.tsukuba.ac.jp/~renkei/isetr_a01-1/tools/gpv_tools.pdf)
