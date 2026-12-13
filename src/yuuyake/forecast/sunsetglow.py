"""对照组「sunsetglow 式」：按 sunsetglow 的方法独立复现的截面光线追踪。

原仓库：https://github.com/b-z/sunsetglow （核对版本 ecb25f5，2026-12-06，GPL-3.0）。这里不拷代码，
按它的方法说明和参数独立重写，用作「别人的方法在同一份输入上表现如何」的对照。

方法（拆解见 docs/research/reference-models.md）：
1. 沿太阳方位从 -300 到 +700 km、高度 0–13 km 切一张截面，格子 10 km × 0.25 km；
   每个气压层占据它和上下相邻层中点之间的一层，云量来自模式的气压层云量；
2. 「云块」模型：一层里的云量 c 不均匀铺开，而是 30 km 一块，光可以从缝里透过：
   每走 30 km，以 1 - c 的概率是晴空，否则穿过一块云（透过率 exp(-β·30)）；
3. 每个有云的格子、日落前 10 分钟到日落后 44 分钟的每个时刻，朝太阳在弯曲地球上追光线，
   在 650 / 550 / 450 nm 累计空气分子（瑞利）、气溶胶和云的消光；
4. 观测者沿天空弧（太阳一侧地平线 → 天顶 → 背日一侧）发视线，累计被照亮的云；
5. 每条视线按亮度和偏红程度算「发光」，整条弧的平均是覆盖率；覆盖率对时间积分得到鲜艳度指数
   （整条弧亮 6 分钟 ≈ 1.0），并给出持续时间、峰值时刻和颜色。指数未校准，原版按上海 20 次实况把「小烧」切在 1.0 附近。

和原版的差别（有意为之）：
- 输入换成本项目同一次发布的 MSM / ECMWF（原版默认 GFS）。MSM 在 Open-Meteo 上只有 8 个气压层（1000–300 hPa），
  ECMWF 用 0.25° 开放数据的 10 个层（1000–200 hPa）；层的高度和温度按标准大气，按观测点的 500 hPa 高度和温度整体校正；
- 截面列：近处（±50 km）用模式原生格点，远处按 0.5° 格点就近取值，列距 50–100 km（原版每 50 km 一列）；
- 不算地形（原版的 --flat）；气溶胶整张截面都用观测点的值；
- 只给视线实际看到的有云格子追光线（结果与全部追踪相同，快约 5 倍）。

2026-12-13 用同一份合成截面对比过原版：指数相差不到 0.01（0.607 对 0.610、1.203 对 1.210），每个事件约 0.1 秒。
"""

from __future__ import annotations

import bisect
import math

VERSION = "sunsetglow-repro-1"

R_EARTH = 6371.0
LAMBDAS = (650.0, 550.0, 450.0)
K_RAYLEIGH_550 = 0.0116  # 海平面 550 nm 的瑞利消光（km^-1）
H_RAYLEIGH = 8.0
ANGSTROM = 1.3
HAZE_HEIGHT = 1.0  # 气溶胶标高（km），原版回测得到
DEFAULT_AOD = 0.2
CLOUD_ELEMENT_KM = 30.0
X_MIN, X_MAX, DX = -300.0, 700.0, 10.0
Z_MAX, DZ = 13.0, 0.25
RAY_STEP = 5.0
OFFSETS = tuple(range(-10, 46, 2))  # 日落后（日出前）的分钟数
ANGLES = tuple(1.0 + 0.5 * i for i in range(357))  # 天空弧上的角度（°，从太阳一侧地平线算起）
EYE_KM = 0.002
GRADE_CUTS = (0.3, 1.0, 1.5, 2.0)  # 原版地图：无 / 微烧 / 小烧 / 中烧 / 大烧
GRADE_NAMES = ("无", "微烧", "小烧", "中烧", "大烧")

_KR = tuple(K_RAYLEIGH_550 * (550.0 / lam) ** 4 for lam in LAMBDAS)
_KA = tuple((550.0 / lam) ** ANGSTROM for lam in LAMBDAS)


def grade_of(value: float | None) -> int | None:
    if value is None:
        return None
    return sum(value >= c for c in GRADE_CUTS)


# ---- 气柱 -----------------------------------------------------------------------


def isa_level(p_hpa: float) -> tuple[float, float]:
    """标准大气里某气压层的 (高度 km, 温度 °C)。"""
    z = (1 - (p_hpa / 1013.25) ** (1 / 5.25588)) / 2.25577e-5 / 1000.0
    return z, 15.0 - 6.5 * min(z, 11.0)


def column(levels: dict[int, float | None], t500: float | None = None, z500: float | None = None) -> list[tuple[float, float, float]]:
    """气压层云量（%）→ 按高度排好的 [(高度 km, 温度 °C, 云量 0–1)]。

    高度按标准大气，再按实际 500 hPa 高度（m）整体缩放；温度按标准大气，再按实际 500 hPa 温度整体平移。
    """
    z500_isa, t500_isa = isa_level(500)
    scale = (z500 / 1000.0) / z500_isa if z500 else 1.0
    shift = (t500 - t500_isa) if t500 is not None else 0.0
    out = []
    for p, cover in levels.items():
        if cover is None:
            continue
        z, t = isa_level(p)
        out.append((z * scale, t + shift, max(0.0, min(1.0, cover / 100.0))))
    return sorted(out)


def cloud_beta(temp_c: float) -> float:
    """整层满云时每 km 的消光：暖的水云约 10，冷的冰云约 1。"""
    if temp_c >= -15:
        return 10.0
    if temp_c <= -38:
        return 1.0
    return 10.0 + (temp_c + 15) / -23.0 * (1.0 - 10.0)


def effective_extinction(c: float, beta: float) -> float:
    """云量 c、由 CLOUD_ELEMENT_KM 大小的云块组成的一层的平均消光（见模块说明第 2 点）。"""
    if c <= 0 or beta <= 0:
        return 0.0
    t = 1 - min(c, 1.0) * (1 - math.exp(-beta * CLOUD_ELEMENT_KM))
    return beta if t <= 1e-12 else -math.log(t) / CLOUD_ELEMENT_KM


def _slabs(layers: list[tuple[float, float, float]], nz: int) -> list[tuple[float, float]]:
    """一列在每个高度格上的 (云量, 消光系数 β)：每层占据到上下相邻层中点为止的一段。"""
    out = []
    for k in range(nz):
        z = (k + 0.5) * DZ
        cell = (0.0, 0.0)
        for n, (lz, temp, c) in enumerate(layers):
            lo = (layers[n - 1][0] + lz) / 2 if n > 0 else lz - 0.2
            hi = (layers[n + 1][0] + lz) / 2 if n + 1 < len(layers) else lz + 0.5
            if lo <= z < hi:
                cell = (c, cloud_beta(temp) / max(hi - lo, 0.3))
                break
        out.append(cell)
    return out


class Section:
    """沿太阳方位的截面：ext[i][k] 是格子的平均消光，cf[i][k] 是云量。"""

    def __init__(self, xs: list[float], cols: list[list[tuple[float, float, float]]], aod: float):
        self.nx = round((X_MAX - X_MIN) / DX) + 1
        self.nz = round(Z_MAX / DZ) + 1
        self.aod = aod
        slabs = [_slabs(c, self.nz) for c in cols]
        self.ext = []
        self.cf = []
        for i in range(self.nx):
            x = X_MIN + i * DX
            j = min(max(bisect.bisect_right(xs, x) - 1, 0), len(xs) - 2) if len(xs) > 1 else 0
            if len(xs) == 1:
                a, b, f = slabs[0], slabs[0], 0.0
            else:
                f = min(max((x - xs[j]) / (xs[j + 1] - xs[j]), 0.0), 1.0)
                a, b = slabs[j], slabs[j + 1]
            ext_col, cf_col = [], []
            for k in range(self.nz):
                c = a[k][0] * (1 - f) + b[k][0] * f
                beta = a[k][1] * (1 - f) + b[k][1] * f
                cf_col.append(c)
                ext_col.append(effective_extinction(c, beta))
            self.ext.append(ext_col)
            self.cf.append(cf_col)

    def cell(self, x: float, z: float) -> tuple[int, int]:
        i = round((x - X_MIN) / DX)
        i = 0 if i < 0 else (self.nx - 1 if i >= self.nx else i)  # 截面以外沿用边上的一列
        k = math.floor(z / DZ)
        return i, (k if 0 <= k < self.nz else -1)


# ---- 光线 -----------------------------------------------------------------------


def sun_transmission(sec: Section, x: float, z: float, depression: float) -> tuple[float, float, float] | None:
    """到达 (x, z) 的阳光在三个波长上的透过率；被地面或厚云挡住时返回 None。

    压平的坐标里，从 (x, z) 朝太阳的光线高度是 h(s) = z - d·s + s²/2R，d = 太阳俯角 - x/R。
    """
    d_x = depression - x / R_EARTH
    tau_r = tau_a = tau_c = 0.0
    s = 0.0
    ext = sec.ext
    nz = sec.nz
    while True:
        s += RAY_STEP
        h = z - d_x * s + s * s / (2 * R_EARTH)
        if h <= 0.0:  # 不算地形：海平面
            return None
        if h > 30.0 or s > 2500.0:
            break
        tau_r += math.exp(-h / H_RAYLEIGH) * RAY_STEP
        tau_a += math.exp(-h / HAZE_HEIGHT) * RAY_STEP
        i = round((x + s - X_MIN) / DX)
        if i >= sec.nx:
            i = sec.nx - 1
        k = int(h / DZ)
        if k < nz:
            tau_c += ext[i][k] * RAY_STEP
            if tau_c > 12:
                return None
    tau_a *= sec.aod / HAZE_HEIGHT
    return tuple(math.exp(-(kr * tau_r + ka * tau_a + tau_c)) for kr, ka in zip(_KR, _KA, strict=True))


def render(sec: Section, depression: float, angles=ANGLES) -> list[tuple[float, float, float]]:
    """沿天空弧每个角度看到的被照亮云的 RGB 亮度（相对入射阳光）。"""
    field: dict[tuple[int, int], tuple | None] = {}
    pixels = []
    ext = sec.ext
    for ang in angles:
        a = math.radians(ang)
        direction = 1.0 if ang < 90 else -1.0
        elev = a if ang < 90 else math.pi - a
        ce, se = math.cos(elev), math.sin(elev)
        T = 1.0
        tau_r = tau_a = 0.0
        acc = [0.0, 0.0, 0.0]
        s = 0.0
        while T > 0.01:
            ds = 1.0 if s < 100 else 2.0
            s += ds
            xh = s * ce
            h = EYE_KM + s * se + xh * xh / (2 * R_EARTH)
            x = direction * xh
            if h > Z_MAX or x > X_MAX or x < X_MIN:
                break
            tau_r += math.exp(-h / H_RAYLEIGH) * ds
            tau_a += math.exp(-h / HAZE_HEIGHT) * ds
            i = round((x - X_MIN) / DX)
            k = int(h / DZ)
            e = ext[i][k]
            if e <= 0:
                continue
            hit = T * (1 - math.exp(-e * ds))
            key = (i, k)
            if key not in field:
                cx = X_MIN + i * DX
                field[key] = sun_transmission(sec, cx, k * DZ - 0.01, depression) if sec.cf[i][k] > 0.03 else None
            light = field[key]
            if light is not None:
                ta = tau_a * sec.aod / HAZE_HEIGHT
                for c in range(3):
                    acc[c] += hit * light[c] * math.exp(-(_KR[c] * tau_r + _KA[c] * ta))
            T -= hit
        pixels.append((acc[0], acc[1], acc[2]))
    return pixels


def _luminance(rgb: tuple[float, float, float]) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def pixel_glow(rgb: tuple[float, float, float]) -> tuple[float, float]:
    """(亮度权重 0–1, 偏红程度 0–1)。亮于入射阳光 1/30 算亮，暗于 1/5000 看不见；B/R > 0.5 是金黄而不是霞。"""
    r, _, b = rgb
    lum = _luminance(rgb)
    if lum <= 2e-4:
        return 0.0, 0.0
    lo, hi = math.log10(2e-4), math.log10(1 / 30)
    bright = min(max((math.log10(lum) - lo) / (hi - lo), 0.0), 1.0)
    sat = min(max((0.5 - b / r) / 0.45, 0.0), 1.0) if r > 0 else 0.0
    return bright, sat


def hue_name(rgb: tuple[float, float, float]) -> str | None:
    r, g, b = rgb
    if r <= 0:
        return None
    gr, br = g / r, b / r
    if gr > 0.8:
        return "金黄/白"
    if gr > 0.55:
        return "橙黄"
    if gr > 0.35:
        return "橙红"
    return "深红" if br < 0.15 else "粉紫"


def forecast(xs: list[float], cols: list[list[tuple[float, float, float]]], aod: float | None, sun_elevations: dict[int, float]) -> dict:
    """sun_elevations：{偏移分钟: 太阳高度 °}，偏移按 OFFSETS（日落为之后、日出为之前）。"""
    if not cols or not any(cols):
        return {"value": None, "grade": None}
    sec = Section(list(xs), cols, DEFAULT_AOD if aod is None else aod)
    step = OFFSETS[1] - OFFSETS[0]
    coverage, peaks = [], []
    for m in OFFSETS:
        pixels = render(sec, math.radians(-sun_elevations[m]))
        g = [pixel_glow(p) for p in pixels]
        coverage.append(sum(w * s for w, s in g) / len(g))
        # 这一时刻最亮的发光像素，用来给颜色起名
        peaks.append(max(zip(pixels, g, strict=True), key=lambda pg: pg[1][0] * _luminance(pg[0]))[0])
    index = sum(c * step for c in coverage) / 6
    lit = [m for m, c in zip(OFFSETS, coverage, strict=True) if c > 0.02]
    peak_i = max(range(len(coverage)), key=lambda i: coverage[i])
    return {
        "value": round(index, 3),
        "grade": grade_of(index),
        "duration_min": len(lit) * step,
        "peak_min": OFFSETS[peak_i] if lit else None,
        "peak_coverage": round(coverage[peak_i], 3),
        "hue": hue_name(peaks[peak_i]) if lit else None,
    }
