# Yuuyake（夕焼け）

面向日本的朝霞 / 晚霞（火烧云）预测。路线是「物理光线追踪 + 统计标定」，并用公开相机的实况图做弱标签来标定和微调。

当前阶段：**数据采集 + 基线推测 + 可视化**。
- 采集器在每台气象厅火山监视相机所在地的日出、日落前后窗口内，每分钟轮询一次，存下上游产生的每一帧（上游每 2 分钟一帧）；
- 每天两次发布推测，永久存档：本站基线（分层云量 + 日光路径）和两个对照组（按 Skyglow、sunsetglow 的方法独立重写），都用 ECMWF 的数据算；每天用 Claude 给相机画面打分，作为实况与推测对比；
- 网页（推测、回顾、看板、说明）公开在 VM 的 8082 端口；在推测页点地图上的任意位置，浏览器会直接向 Open-Meteo 取数，推测那里的指数。网页是给摄影爱好者的趣味推测，**不是天气预报**；
- 都部署在 GCP VM 上，由 Remote Dashboard 监控。

## 快速开始

需要 Python ≥ 3.11，采集器不依赖任何第三方包。

```powershell
$env:PYTHONPATH = "src"
python -m yuuyake catalog list --facing west      # 朝西（拍晚霞）的相机
python -m yuuyake windows                         # 今天各相机的采集窗口
python -m yuuyake collect once                    # 立即跑一轮（窗口外不会下载）
python -m yuuyake collect backfill --days 1       # 补采今天已结束窗口缺失的帧
python -m yuuyake collect stats                   # 数据量与硬盘占用估算
python -m yuuyake collect prune --dry-run         # 看哪些过期原图会被删除（原图保留 30 天）
python -m yuuyake forecast issue --dry-run        # 估算一次推测发布的调用次数
python -m yuuyake forecast issue --camera 31401   # 发布一次推测（调用 Open-Meteo）并存档
python -m yuuyake forecast show                   # 查看最近一次发布（三种方法）
python -m yuuyake forecast redo --since 2026-12-12 --methods yuuyake   # 方法改版后重算旧发布（另存，原存档保留）
python -m yuuyake label run --dry-run             # 待标注的事件数（不调用 Claude）
python -m yuuyake label show --date 2026-12-12    # 某天的弱标签
python -m yuuyake web serve                       # 网页 http://127.0.0.1:8797（读 YUUYAKE_DATA_DIR 下的数据）
python -m unittest discover -s tests -t tests     # 测试（不访问网络）
```

数据默认写到 `./data`（可用 `YUUYAKE_DATA_DIR` 改）。

## 文档

- [AGENTS.md](AGENTS.md)：仓库规则（开发、合规、部署、文档）
- [docs/PLAN.md](docs/PLAN.md)：阶段规划
- [docs/DESIGN.md](docs/DESIGN.md)：设计
- [docs/PROGRESS.md](docs/PROGRESS.md)：进度
- [docs/OPERATIONS.md](docs/OPERATIONS.md)：部署与运维
- [docs/research/](docs/research/)：参考模型、相机源、技术路线调研

## 数据来源与署名

相机图像：出典：気象庁ホームページ（[監視カメラ画像](https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php)），依《公共データ利用規約（第1.0版）》使用。图像和派生数据不包含在本仓库中。

数值预报：Weather data by [Open-Meteo.com](https://open-meteo.com/)（CC BY 4.0），模式来自 ECMWF IFS（含 0.25° 开放数据），气溶胶来自 CAMS。

对照组的方法：[couletian/Skyglow](https://github.com/couletian/Skyglow)（仓库没有许可证）和 [b-z/sunsetglow](https://github.com/b-z/sunsetglow)（GPL-3.0）。本仓库没有拷贝它们的代码，`src/yuuyake/forecast/skyglow.py`、`sunsetglow.py` 是按公开的方法和参数独立重写的，与原版的差别见 [docs/research/reference-models.md](docs/research/reference-models.md)。

地图：地図：[国土地理院](https://maps.gsi.go.jp/development/ichiran.html)（淡色地図）。网页里的 [Leaflet](https://leafletjs.com/) 1.9.4 放在 `web/vendor/leaflet/`（BSD-2-Clause，许可证同目录）。
