"""基线火烧云指数 v0：只用分层云量的经验公式，作为后续物理模型和标定层要超过的对照。

**这不是最终模型。** 它的作用是：
1. 让「发布 → 存档 → 事后和相机标签比较」的整条链路先跑起来；
2. 给出一个可解释、可复现的基线分数，后面每一版模型都和它比。

思路（参考 Skyglow / sunsetglow 的物理直觉，独立实现）：
- 画布：观测点和太阳方向 50 km 以内的中、高云。没有云就没有东西可以被染红；
- 光路：太阳方向 100–300 km 的低云会挡住掠射过来的阳光（见 geometry.ray_height_km）；
- 视线：观测点头顶的低云会挡住看向中高云的视线。

另有一个「只看云量」的朴素基线：总云量 50% 左右最好，作为最低对照。
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, pstdev

VERSION = "baseline-v0"
GRADE_THRESHOLDS = (0.10, 0.25, 0.45, 0.65)  # glow → 0–4 级
CANVAS_SATURATION = 0.6  # 中高云覆盖到 60% 就足够当画布
NEAR_KM = 50.0
FAR_KM = (100.0, 300.0)


@dataclass(frozen=True)
class Score:
    glow: float | None
    grade: int | None
    canvas: float | None = None
    path_clear: float | None = None
    view: float | None = None
    naive: float | None = None

    def as_dict(self) -> dict:
        return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def grade_of(glow: float | None) -> int | None:
    if glow is None:
        return None
    return sum(glow >= t for t in GRADE_THRESHOLDS)


def score_path(distances_km: list[float], low: list, mid: list, high: list, total: list) -> Score:
    """distances_km 与各层云量（%，可含 None）一一对应，第 0 个必须是观测点。"""

    def frac(x):
        return None if x is None else max(0.0, min(1.0, x / 100.0))

    low, mid, high, total = ([frac(v) for v in s] for s in (low, mid, high, total))
    near = [i for i, d in enumerate(distances_km) if d <= NEAR_KM]
    far = [i for i, d in enumerate(distances_km) if FAR_KM[0] <= d <= FAR_KM[1]]
    naive = None if total[0] is None else max(0.0, 1.0 - abs(total[0] - 0.5) / 0.5)

    mh = [1 - (1 - mid[i]) * (1 - high[i]) for i in near if mid[i] is not None and high[i] is not None]
    far_low = [low[i] for i in far if low[i] is not None]
    if not mh or not far_low or low[0] is None:
        return Score(None, None, naive=naive)
    canvas = mean(mh)
    path_clear = 1.0 - (0.5 * max(far_low) + 0.5 * mean(far_low))
    view = 1.0 - 0.7 * low[0]
    glow = min(1.0, canvas / CANVAS_SATURATION) * path_clear * view
    return Score(glow, grade_of(glow), canvas, path_clear, view, naive)


def ensemble(scores: dict[str, Score]) -> dict:
    """多模式汇总：平均指数、模式间离散度、≥2 级的模式占比（粗略的概率）。"""
    glows = [s.glow for s in scores.values() if s.glow is not None]
    if not glows:
        return {"glow": None, "grade": None, "spread": None, "p_grade_ge2": None, "n_models": 0}
    g = mean(glows)
    return {
        "glow": round(g, 3),
        "grade": grade_of(g),
        "spread": round(pstdev(glows), 3),
        "p_grade_ge2": round(sum(grade_of(x) >= 2 for x in glows) / len(glows), 3),
        "n_models": len(glows),
    }
