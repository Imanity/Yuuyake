"""本站基线火烧云指数：只用分层云量的经验公式，作为后续物理模型和标定层要超过的对照。

**这不是最终模型。** 它的作用是：
1. 让「发布 → 存档 → 事后和相机标签比较」的整条链路先跑起来；
2. 给出一个可解释、可复现的基线分数，后面每一版模型都和它比。

思路（参考 Skyglow / sunsetglow 的物理直觉，独立实现）：
- 画布：观测点和太阳方向 50 km 以内的中、高云。没有云就没有东西可以被染红；
- 缝隙：近处总云量接近满天时，阳光找不到缝隙照到云底，云层又往往很厚，画面是灰的；
- 光路：太阳方向 100–300 km 的云会挡住掠射过来的阳光。低云直接挡光；
  中云在 300 km 处仍然很多，说明云层一直延伸到更远处，光线在 450 km 以外重新抬升时会再穿过它（见 geometry.ray_height_km），
  所以也算挡光，权重低一些；卷云很薄，只算一点；
- 视线：观测点头顶的低云会挡住看向中高云的视线。

另有一个「只看云量」的朴素基线：总云量 50% 左右最好，作为最低对照。

版本：
- v0（2026-12-12 起）：光路只看远处低云。12/13 满天中高云、一直延伸到太阳方向 300 km 以外的阴天，
  被打成了 3–4 级，实况是灰的；
- v1（2026-12-13 写成）：加上「缝隙」和远处中、高云挡光两项。v1 只用 v0 存档里已有的输入，旧存档可以零调用重算。
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean

VERSION = "baseline-v1"
GRADE_THRESHOLDS = (0.10, 0.25, 0.45, 0.65)  # glow → 0–4 级
CANVAS_SATURATION = 0.6  # 中高云覆盖到 60% 就足够当画布
NEAR_KM = 50.0
FAR_KM = (100.0, 300.0)
FAR_BLOCK = {"low": 1.0, "mid": 0.7, "high": 0.2}  # 远处各层云挡光的权重
OVERCAST = (0.85, 0.35)  # 近处总云量超过 85% 后，画布打折，到满天时只剩 35%


@dataclass(frozen=True)
class Score:
    glow: float | None
    grade: int | None
    canvas: float | None = None
    gaps: float | None = None
    path_clear: float | None = None
    view: float | None = None
    naive: float | None = None

    def as_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def grade_of(glow: float | None) -> int | None:
    if glow is None:
        return None
    return sum(glow >= t for t in GRADE_THRESHOLDS)


def _frac(x):
    return None if x is None else max(0.0, min(1.0, x / 100.0))


def gaps_factor(total_near: list[float]) -> float:
    """近处平均总云量（0–1）→ 画布折扣（1 表示云间有足够缝隙）。"""
    if not total_near:
        return 1.0
    start, floor = OVERCAST
    t = mean(total_near)
    if t <= start:
        return 1.0
    return 1.0 - (1.0 - floor) * min(1.0, (t - start) / (1.0 - start))


def far_block(low: float, mid: float | None, high: float | None) -> float:
    """远处一个点上的挡光程度（0–1）：各层按权重叠加。"""
    clear = 1.0 - low
    if mid is not None:
        clear *= 1.0 - FAR_BLOCK["mid"] * mid
    if high is not None:
        clear *= 1.0 - FAR_BLOCK["high"] * high
    return 1.0 - clear


def score_path(distances_km: list[float], low: list, mid: list, high: list, total: list) -> Score:
    """distances_km 与各层云量（%，可含 None）一一对应，第 0 个必须是观测点。远处的总云量可以缺。"""
    low, mid, high, total = ([_frac(v) for v in s] for s in (low, mid, high, total))
    near = [i for i, d in enumerate(distances_km) if d <= NEAR_KM]
    far = [i for i, d in enumerate(distances_km) if FAR_KM[0] <= d <= FAR_KM[1]]
    naive = None if total[0] is None else max(0.0, 1.0 - abs(total[0] - 0.5) / 0.5)

    mh = [1 - (1 - mid[i]) * (1 - high[i]) for i in near if mid[i] is not None and high[i] is not None]
    blocks = [far_block(low[i], mid[i], high[i]) for i in far if low[i] is not None]
    if not mh or not blocks or low[0] is None:
        return Score(None, None, naive=naive)
    canvas = mean(mh)
    gaps = gaps_factor([total[i] for i in near if total[i] is not None])
    path_clear = 1.0 - (0.5 * max(blocks) + 0.5 * mean(blocks))
    view = 1.0 - 0.7 * low[0]
    glow = min(1.0, canvas / CANVAS_SATURATION) * gaps * path_clear * view
    return Score(glow, grade_of(glow), canvas, gaps, path_clear, view, naive)
