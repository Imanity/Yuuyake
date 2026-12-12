# 预报数据源核实记录

2026-12-13 实际调用核实，结论直接决定「预报存档」怎么做。路线见 [japan-forecast-roadmap.md](japan-forecast-roadmap.md)，实现见 [DESIGN.md](../DESIGN.md#预报)。

## 结论

1. **分层云量的历史预报可以事后补取，不必抢着自己存。** Open-Meteo 的 Single Runs API 能按起报时刻取回任意一次模式运行。大多数模式从 2026-04-02 起有存档，低 / 中 / 高云量都有。
2. Previous Runs API 的 `_previous_dayN` 变量**只有总云量**，没有分层云量，不能用来做火烧云特征。文档说 JMA 从 2018 年起有数据，但实测 2018-06-01 的 `cloud_cover_previous_day1` 全是空值。
3. 所以本项目的「预报存档」= **每天两次按固定规则发布基线预报，并把用到的输入和输出永久存下来**（全量每次约 60 KB，一年约 45 MB）。这既是诚实回测的记录，也是对第三方存档的保险。12/12 起有相机标签的日子，都能用 Single Runs API 按同一规则补算。
4. 京都大学生存圈研究所的 MSM 存档是「面向教育研究机构的再分发」，个人项目不在范围内，不使用。
5. 向日葵卫星数据：NOAA 在 AWS 上的公开桶有 2015 年 7 月以来的全圆盘存档，可以事后取，同样不必自己存。注意 2025-10-11 起 NOAA 曾中断接收数据，后来恢复，那段缺口是否补齐未确认。
6. ECMWF 开放数据：官方门户只保留最近 2–4 天，但 AWS、Azure、GCP 上的镜像保留得长得多。CC BY 4.0。

## Open-Meteo 细节

| 项目 | 核实结果 |
| --- | --- |
| Forecast API | 实时；`models=` 可一次取多个模式；`start_hour` / `end_hour` 可裁剪时段；支持 POST |
| Single Runs API | `run=YYYY-MM-DDTHH:MM`（UTC 起报时刻）；**不接受 `start_hour`**，用 `forecast_hours` 从起报时刻往后数；每个模式每 3 小时最多存一次运行 |
| Previous Runs API | `_previous_day1` = 有效时刻前 24 小时的那次预报；**只有总云量** |
| Historical Forecast API | 拼接各次运行的前几个小时，接近分析场，不是真实时效的预报；JMA MSM 2025-01-10 的分层云量一整天都是 0，可疑，不使用 |
| 计费 | 每个坐标算 1 次调用（实测 3 个坐标 `X-RateLimit-Cost: 3.0`）；变量超过 10 个或时长超过 2 周会加倍 |
| 免费层限额 | 每分钟 600、每小时 5,000、每天 10,000、每月 300,000 次；按 IP 计 |
| 用途限制 | 免费层只限非商业。有订阅或广告的网站、应用属于商业，要买付费套餐（Standard 档不含 Single Runs，要 Professional） |
| 许可 | 数据 CC BY 4.0，对外展示要注明来源并说明改动；服务端代码 AGPLv3，可自建 |
| 模式元数据 | `https://api.open-meteo.com/data/<模型目录>/static/meta.json` 给出最近一次的起报和可取时刻 |

### 各模式的起报与可取时刻（2026-12-12 实测）

| 模式 | `models=` | 元数据目录 | 起报 → 可取 | 起报间隔 | 本项目取的保守延迟 |
| --- | --- | --- | --- | --- | --- |
| 气象厅 MSM 5 km | `jma_msm` | `jma_msm` | 15:00 → 18:30 UTC，约 3.5 小时 | 3 小时 | 4 小时 |
| ECMWF IFS 9 km | `ecmwf_ifs` | `ecmwf_ifs` | 12:00 → 18:28，约 6.5 小时 | 6 小时 | 7 小时 |
| NCEP GFS | `gfs_seamless` | `ncep_gfs013` | 06:00 → 11:28，约 5.5 小时 | 6 小时 | 不使用 |
| DWD ICON 全球 | `icon_seamless` | 未找到 | —— | 6 小时 | 不使用 |
| ECMWF AIFS | `ecmwf_aifs025_single` | 同名 | 12:00 → 17:37 | 6 小时 | 暂未使用 |
| 气象厅 GSM | `jma_gsm` | 同名 | 06:00 → 15:32 | 6 小时 | 暂未使用（0.5°，太粗） |

另外，Single Runs 存档比 Forecast API 晚到：12/12 12 UTC 的 GFS 在 20:22 UTC 时 Forecast API 早已可取，Single Runs 还返回「No data is available」。所以发布时如果最新一次运行取不到，就退回上一个周期，并在存档里记下实际用的是哪一次。

### 云量的含义

- JMA MSM 的低 / 中 / 高云量是模式原生的（低云 3 km 以下，中云 3–8 km，高云 8 km 以上）。
- JMA 模式的**气压层**云量是 Open-Meteo 用相对湿度反推的（Sundqvist 1989），和上面的分层云量不一定一致，暂不使用。
- 同一地点各模式差别很大：12/13 日出富士山一带，GFS 给出沿途低云 100%，MSM 只有 0–43%。这正是多模式集合和标定层要解决的问题。

## 本项目的调用量

一次发布覆盖之后 24 小时内的 182 个事件。每个事件沿太阳方向取 6 个点（0、25、50、100、200、300 km），按各模式格距去重后：

| 模式 | 去重后的点数 |
| --- | --- |
| jma_msm（0.05°） | 约 909 |
| ecmwf_ifs（0.1°） | 约 800 |
| **合计** | **约 1,700 次调用 / 次发布** |

每天发布 2 次，约 3,400 次，在每天 10,000 次以内。剩下的额度够每天补算约 3 次历史发布。最初还用了 GFS、ICON（各约 705 点，合计约 3,100 次），2026-12-13 按项目负责人决定去掉。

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
