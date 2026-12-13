"""对照组「Skyglow 式」：按 Skyglow 的方法独立复现的火烧云指数。

原仓库：https://github.com/couletian/Skyglow （核对版本 6524bf2，2026-10-18）。仓库没有 LICENSE，
**这里不拷代码**，只按它公开的方法和参数重写（参数出处见各常量的注释），用作「别人的方法在同一份输入上表现如何」的对照。

方法（拆解见 docs/research/reference-models.md）：
1. 取观测点和周围三圈（120 / 250 / 380 km）× 8 个方位的点，按「与太阳方位的夹角」和距离加权，得到上游的低、中、高云；
2. 低、中、高三层云各算一个「画布」值（云量越多越好，但会饱和）和到达云底的阳光亮度（分波段的大气透射）；
3. 上游低云多就扣「地平线遮挡」分；能见度、湿度、降水给「通透度」；
4. 7 个分项取对数几率后，用原仓库在上海单点人工定级数据上拟合的岭回归（ridge-v2.1）合成潜在指数，
   再按原仓库的阈值切成 6 档、按 logistic 换成成霞概率。

和原版的差别（有意为之）：
- 输入换成本项目同一次发布的 MSM / ECMWF 单次运行（原版用 Open-Meteo 的 best_match、ECMWF 0.25°、GFS、ICON 实时预报）；
- 上游三圈的点按 0.5° 格点就近取值（原版逐点取），上游气溶胶直接用观测点的值；
- MSM 没有能见度和边界层高度，按原版的缺测处理：能见度由气溶胶和湿度估算，低云底取 1.2 km；
- 原版中心点的方位记为 0°，在夏季日落时会被计入「上游平均」；这里照原样保留（冬季两个事件都不受影响）。

2026-12-13 用原仓库公开的特征表 data/backtest_features.csv（1109 行，只读数据、不运行原代码）核对：
地平线、光照、通透度三项与表一致；画布三项与原版现行代码一致，但表是旧版生成的——
旧版的地影门控陡度是 0.35（逐行最大误差 0.002），现行代码是 0.7，岭回归是在旧版特征上拟合的。
这里跟原版现行代码（也是它网页在用的）保持一致，用 0.7。
"""

from __future__ import annotations

import math

from yuuyake.forecast.geometry import EARTH_RADIUS_KM

VERSION = "skyglow-repro-1"

RINGS_KM = (120.0, 250.0, 380.0)
RING_AZIMUTHS = (0, 45, 90, 135, 180, 225, 270, 315)
UPSTREAM_SCALE_KM = 260.0  # 上游权重随距离 exp(-d/260)
UPSTREAM_MAX_ANGLE = 80.0  # 与太阳方位夹角超过 80° 的点不计入
CENTER_AZIMUTH = 0.0  # 原版中心点的方位

GATE_SHARPNESS = 0.7  # 地影门控的软化宽度（°），原版现行代码的值（特征表是旧版 0.35 生成的，见模块说明）

# 三层云：云底高度（km）、厚度（km）、画布权重。低云云底由边界层高度给出，缺测时 1.2 km。
DECKS = (("high", 8.6, 1.6, 1.00), ("mid", 5.2, 1.2, 0.95), ("low", None, 0.8, 0.45))

# 原仓库 data/model.json 的 ridge-v2.1（在上海 1109 条人工定级记录上拟合）
FEATURES = ("canvas", "canvas_high", "light", "horizon", "purity", "aod", "precip")
RIDGE = {
    "mean": (0.552198, 0.161255, -2.367422, 2.797181, 0.592216, 0.440482, 0.102795),
    "std": (3.094128, 4.104055, 1.6832, 2.09135, 1.012109, 0.334673, 0.303691),
    "coef": (0.209356, 0.170426, 0.134162, 0.291155, 0.054547, -0.108413, -0.142713),
    "intercept": 0.563571,
    "prob_a": 2.661556,
    "prob_b": 1.384075,
    "thresholds": (1.1911, 1.2018, 1.2429, 1.3468, 1.4465),
}
NATIVE_GRADES = ("基本不烧", "微烧", "小烧", "小到中烧", "中到大烧", "大烧")
TO_GRADE = (0, 1, 2, 2, 3, 4)  # 原版 6 档 → 本站 0–4 级（半档向下取）

# 光谱：400–700 nm 每 5 nm，太阳按 5778 K 黑体；瑞利与气溶胶的斜程光学厚度（原仓库 core/spectrum.py 的取值）
RAYLEIGH_TAU_550 = 0.098
RAYLEIGH_SCALE_KM = 7.5
AEROSOL_SCALE_KM = 1.4
AEROSOL_ANGSTROM = 1.3
AEROSOL_AIRMASS_GAIN = 12.0
GRAZING_RAYLEIGH_AIRMASS = 38.0


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def sigmoid(x: float) -> float:
    if x < -60:
        return 0.0
    if x > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


def logit(p: float, eps: float = 0.012) -> float:
    p = clamp(p, eps, 1 - eps)
    return math.log(p / (1 - p))


def grade_of(value: float | None) -> int | None:
    """潜在指数 → 本站 0–4 级。"""
    n = native_grade(value)
    return None if n is None else TO_GRADE[n]


def native_grade(value: float | None) -> int | None:
    if value is None:
        return None
    return sum(value >= t for t in RIDGE["thresholds"])


# ---- 上游加权 -------------------------------------------------------------------


def upstream_weight(sun_az: float, point_az: float, dist_km: float) -> float:
    d = abs((sun_az - point_az + 180) % 360 - 180)
    ang = math.cos(math.radians(d) * 0.5) ** 2 if d < UPSTREAM_MAX_ANGLE else 0.0
    return ang * math.exp(-dist_km / UPSTREAM_SCALE_KM)


def ring_geometry() -> list[tuple[float, float]]:
    """(距离 km, 方位 °)，不含中心点。"""
    return [(d, az) for d in RINGS_KM for az in RING_AZIMUTHS]


def upstream_mean(sun_az: float, samples: list[tuple[float, float, float | None]]) -> float | None:
    """samples: (距离, 方位, 值)；中心点按距离 0、方位 0° 传入。权重和不到 0.2 时返回 None。"""
    num = den = 0.0
    for dist, az, v in samples:
        if v is None:
            continue
        w = upstream_weight(sun_az, az, dist)
        num += w * v
        den += w
    return num / den if den > 0.2 else None


# ---- 光谱 -----------------------------------------------------------------------

_LAMBDAS = [400 + 5 * i for i in range(61)]


def _planck(lam_nm: float, temp: float = 5778.0) -> float:
    lam = lam_nm * 1e-9
    h, c, k = 6.62607015e-34, 2.99792458e8, 1.380649e-23
    return (2 * h * c * c / lam**5) / (math.exp(h * c / (lam * k * temp)) - 1)


def _ybar(lam: float) -> float:
    """CIE 1931 ȳ 的多峰高斯拟合（Wyman, Sloan & Shirley 2013）。"""

    def g(x, mu, s1, s2):
        s = s1 if x < mu else s2
        return math.exp(-0.5 * ((x - mu) / s) ** 2)

    return 0.821 * g(lam, 568.8, 46.9, 40.5) + 0.286 * g(lam, 530.9, 16.3, 31.1)


_WEIGHTS = [(lam, _planck(lam) * _ybar(lam)) for lam in _LAMBDAS]
_WEIGHT_SUM = sum(w for _, w in _WEIGHTS)


def airmass(sun_elev_deg: float, base_km: float) -> tuple[float, float]:
    """(瑞利, 气溶胶) 斜程相对于垂直气柱的倍数。太阳在地平线下时按掠射光线的最低点（切点）高度算。"""
    if sun_elev_deg >= 0:
        s = max(math.sin(math.radians(sun_elev_deg)), 0.005)
        return (
            min(GRAZING_RAYLEIGH_AIRMASS * math.exp(-base_km / RAYLEIGH_SCALE_KM), 1.0 / s),
            min(AEROSOL_AIRMASS_GAIN * math.exp(-base_km / AEROSOL_SCALE_KM), 0.75 / s),
        )
    alpha = math.radians(-sun_elev_deg)
    tangent = max(0.0, base_km - EARTH_RADIUS_KM * alpha * alpha / 2.0)
    return (
        GRAZING_RAYLEIGH_AIRMASS * math.exp(-tangent / RAYLEIGH_SCALE_KM),
        AEROSOL_AIRMASS_GAIN * math.exp(-tangent / AEROSOL_SCALE_KM),
    )


def deck_luminance(base_km: float, sun_elev_deg: float, aod: float) -> float:
    """到达云底的直射光亮度（1 = 未衰减的太阳），按人眼亮度加权。"""
    if sun_elev_deg >= -0.05 and base_km <= 0.05:
        m_ray, m_aer = airmass(max(sun_elev_deg, 0.0), 0.001)
    else:
        m_ray, m_aer = airmass(sun_elev_deg, base_km)
    total = 0.0
    for lam, w in _WEIGHTS:
        tau = RAYLEIGH_TAU_550 * (550.0 / lam) ** 4.1 * m_ray + aod * (550.0 / lam) ** AEROSOL_ANGSTROM * m_aer
        total += w * math.exp(-tau)
    return total / _WEIGHT_SUM


# ---- 分项与合成 -------------------------------------------------------------------


def illumination_limit(base_km: float) -> float:
    """云底进入地影的太阳高度（°）。"""
    return 0.0 if base_km <= 0 else -math.degrees(math.sqrt(2.0 * base_km / EARTH_RADIUS_KM))


def canvas_curve(deck: str, cover_pct: float) -> float:
    u = clamp(cover_pct / 100.0, 0.0, 1.0)
    if deck == "high":
        return 1.0 - math.exp(-3.1 * u)
    if deck == "mid":
        c = 1.0 - math.exp(-3.7 * u)
        return c * 0.86 if u > 0.94 else c
    return 0.52 * (1.0 - math.exp(-1.5 * u))


def features(w: dict, sun_elev: float) -> dict:
    """w：cc_low/cc_mid/cc_high（%）、*_up（上游加权）、rh（%）、precip（mm/h）、vis（m）、blh（m）、aod、aod_up。"""
    blh = w.get("blh") or 0
    bases = {"high": 8.6, "mid": 5.2, "low": clamp(blh / 1000.0, 0.45, 2.2) if blh else 1.2}
    aod = clamp(w["aod"] if w.get("aod") is not None else 0.15, 0.02, 1.2)
    aod_up = clamp(w["aod_up"] if w.get("aod_up") is not None else aod, 0.02, 1.5)
    decks = {}
    for key, _, thick, weight in DECKS:
        eff = bases[key] + 0.45 * thick
        gate = 1.0 / (1.0 + math.exp(-(sun_elev - illumination_limit(eff)) / GATE_SHARPNESS))
        canvas = canvas_curve(key, w.get("cc_" + key) or 0.0) * weight * gate
        decks[key] = (canvas, deck_luminance(eff, sun_elev, aod if key == "low" else aod_up))
    total = sum(c for c, _ in decks.values())
    canvas = 1.0 - math.prod(1.0 - c for c, _ in decks.values()) if total > 1e-6 else 0.0
    light = sum(c * lum for c, lum in decks.values()) / total if total > 1e-6 else 0.0

    def up(key):
        v = w.get(f"cc_{key}_up")
        return clamp((v if v is not None else (w.get(f"cc_{key}") or 0)) / 100.0, 0, 1)

    horizon = 1.0 - 0.85 * sigmoid((up("low") - 0.62) / 0.10)
    horizon *= 1.0 - 0.25 * sigmoid((up("mid") - 0.85) / 0.08)
    horizon *= 1.0 - 0.30 * sigmoid((clamp((w.get("cc_low") or 0) / 100.0, 0, 1) - 0.80) / 0.08)
    horizon = clamp(horizon, 0.05, 1.0)

    rh = w["rh"] if w.get("rh") is not None else 60.0
    if w.get("vis") is None:  # 缺能见度时按 Koschmieder 由气溶胶和湿度估算
        growth = (1.0 - clamp(rh, 5, 99) / 100.0) ** -0.55
        vis_km = clamp(3.912 / (aod / 1.4 * growth + 0.012), 1.0, 80.0)
    else:
        vis_km = w["vis"] / 1000.0
    precip = w.get("precip") or 0.0
    purity = (0.62 + 0.38 * sigmoid((vis_km - 12) / 4.0)) * (1.0 - 0.28 * sigmoid((rh - 92) / 4.0))
    if precip >= 0.05:
        purity *= 0.55 if precip < 0.6 else 0.28
    return {
        "canvas": clamp(canvas, 0, 0.999),
        "canvas_high": clamp(decks["high"][0], 0, 0.999),
        "light": clamp(light, 0, 1),
        "horizon": horizon,
        "purity": clamp(purity, 0.05, 1.0),
        "aod": aod,
        "precip": precip,
    }


def assess(w: dict, sun_elev: float) -> dict:
    """一次日出 / 日落的 Skyglow 式结果：value（潜在指数）、grade（本站 0–4 级）、原版档位和成霞概率。"""
    if w.get("cc_low") is None or w.get("cc_mid") is None or w.get("cc_high") is None:
        return {"value": None, "grade": None}
    f = features(w, sun_elev)
    x = (
        logit(f["canvas"]),
        logit(f["canvas_high"] * 1.6),
        math.log(max(f["light"], 0.004)),
        logit(f["horizon"]),
        logit(f["purity"]),
        f["aod"],
        1.0 if f["precip"] >= 0.2 else 0.0,
    )
    z = RIDGE["intercept"] + sum(
        b * (xi - mu) / (sd or 1.0) for xi, mu, sd, b in zip(x, RIDGE["mean"], RIDGE["std"], RIDGE["coef"], strict=True)
    )
    idx = clamp(z, -1.0, 6.5)
    native = native_grade(idx)
    return {
        "value": round(idx, 3),
        "grade": TO_GRADE[native],
        "native_grade": native,
        "prob": round(sigmoid(RIDGE["prob_a"] * (idx - RIDGE["prob_b"])), 3),
        **{k: round(v, 3) for k, v in f.items() if k in ("canvas", "light", "horizon", "purity")},
    }
