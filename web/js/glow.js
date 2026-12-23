// 单点推测的计算部分：太阳位置、取点几何、三种推测方法。不碰 DOM，也不发请求，浏览器和 Node 都能跑。
//
// 这是服务器版的逐项移植，公式、常量和出处以 Python 版为准：
//   yuuyake/solar.py、forecast/geometry.py、forecast/baseline.py、forecast/skyglow.py、forecast/sunsetglow.py。
// 改了 Python 版的方法要同步改这里：tests/test_point.py 用 Node 跑这份代码，和 Python 版逐项比对。

export const VERSIONS = { yuuyake: "baseline-v2", skyglow: "skyglow-repro-1", sunsetglow: "sunsetglow-repro-1" };

const R_EARTH = 6371.0;
const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;
const mod = (a, n) => ((a % n) + n) % n;
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
const mean = (xs) => xs.reduce((a, b) => a + b, 0) / xs.length;
const has = (x) => x !== null && x !== undefined;
const countGe = (v, cuts) => cuts.reduce((n, c) => n + (v >= c ? 1 : 0), 0);

/** 和 Python 的 round() 一样，正好在 .5 时取偶数。截面追光线时会正好落在 .5 上。 */
export function roundEven(x) {
  const f = Math.floor(x);
  const d = x - f;
  if (d < 0.5) return f;
  if (d > 0.5) return f + 1;
  return f % 2 === 0 ? f : f + 1;
}
export const roundTo = (x, digits) => (has(x) ? roundEven(x * 10 ** digits) / 10 ** digits : null);

// ---- 太阳位置（solar.py）。时刻一律用 UTC 毫秒 ---------------------------------------

const DAY_MS = 86400000;

function sunParams(ms) {
  const jc = (ms / DAY_MS + 2440587.5 - 2451545.0) / 36525.0;
  const l0 = mod(280.46646 + jc * (36000.76983 + jc * 0.0003032), 360);
  const m = rad(357.52911 + jc * (35999.05029 - 0.0001537 * jc));
  const e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc);
  const c =
    Math.sin(m) * (1.914602 - jc * (0.004817 + 0.000014 * jc)) + Math.sin(2 * m) * (0.019993 - 0.000101 * jc) + Math.sin(3 * m) * 0.000289;
  const omega = rad(125.04 - 1934.136 * jc);
  const appLong = rad(l0 + c - 0.00569 - 0.00478 * Math.sin(omega));
  const obliq = rad(23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60 + 0.00256 * Math.cos(omega));
  const decl = Math.asin(Math.sin(obliq) * Math.sin(appLong));
  const y = Math.tan(obliq / 2) ** 2;
  const l = rad(l0);
  const eqTime =
    4 *
    deg(
      y * Math.sin(2 * l) -
        2 * e * Math.sin(m) +
        4 * e * y * Math.sin(m) * Math.cos(2 * l) -
        0.5 * y * y * Math.sin(4 * l) -
        1.25 * e * e * Math.sin(2 * m),
    );
  return { decl, eqTime };
}

/** 太阳几何高度角（不含折射）和方位角（自正北顺时针），单位度。 */
export function sunPosition(ms, lat, lon) {
  const { decl, eqTime } = sunParams(ms);
  const minutes = mod(ms, DAY_MS) / 60000;
  const ha = rad(mod(minutes + eqTime + 4 * lon, 1440) / 4 - 180);
  const p = rad(lat);
  const cosZen = Math.sin(p) * Math.sin(decl) + Math.cos(p) * Math.cos(decl) * Math.cos(ha);
  const az = deg(Math.atan2(Math.sin(ha), Math.cos(ha) * Math.sin(p) - Math.tan(decl) * Math.cos(p))) + 180;
  return { elevation: 90 - deg(Math.acos(clamp(cosZen, -1, 1))), azimuth: mod(az, 360) };
}

/** 日本日期 day（YYYY-MM-DD）的日出 / 日落时刻（UTC 毫秒，和 collector/windows.py 一样舍到整秒）；没有日出日落时返回 null。 */
export function sunEvent(day, event, lat, lon) {
  const midnight = Date.parse(`${day}T00:00:00Z`);
  let guess = midnight + 3 * 3600000; // 日本正午
  for (let i = 0; i < 3; i++) {
    const { decl, eqTime } = sunParams(guess);
    const cosHa = Math.cos(rad(90.833)) / (Math.cos(rad(lat)) * Math.cos(decl)) - Math.tan(rad(lat)) * Math.tan(decl);
    if (!(cosHa >= -1 && cosHa <= 1)) return null;
    const ha = deg(Math.acos(cosHa));
    const noon = 720 - 4 * lon - eqTime;
    guess = midnight + (event === "sunrise" ? noon - 4 * ha : noon + 4 * ha) * 60000;
  }
  return Math.floor(guess / 1000) * 1000;
}

// ---- 几何（geometry.py）-------------------------------------------------------------

/** 从 (lat, lon) 沿方位角走 km 公里后的位置（大圆）。 */
export function destination(lat, lon, azimuth, km) {
  if (km === 0) return [lat, lon];
  const p1 = rad(lat);
  const a = rad(azimuth);
  const dr = km / R_EARTH;
  const p2 = Math.asin(Math.sin(p1) * Math.cos(dr) + Math.cos(p1) * Math.sin(dr) * Math.cos(a));
  const l2 = rad(lon) + Math.atan2(Math.sin(a) * Math.sin(dr) * Math.cos(p1), Math.cos(dr) - Math.sin(p1) * Math.sin(p2));
  return [roundTo(deg(p2), 4), roundTo(mod(deg(l2) + 540, 360) - 180, 4)];
}

export function distanceKm(lat1, lon1, lat2, lon2) {
  const h = Math.sin(rad(lat2 - lat1) / 2) ** 2 + Math.cos(rad(lat1)) * Math.cos(rad(lat2)) * Math.sin(rad(lon2 - lon1) / 2) ** 2;
  return 2 * R_EARTH * Math.asin(Math.sqrt(h));
}

// ---- 本站基线（baseline.py）-----------------------------------------------------------

export const BASE = { grades: [0.1, 0.5, 0.75, 0.9], saturation: 0.15, nearKm: 50, farKm: [100, 300], low: 0.5, mid: 1, high: 0.5, view: 1, overcast: [0.85, 0.35] };

/** 沿太阳方向各距离上的分层云量（%，可以缺）；第 0 个是观测点。 */
export function baseline(distances, rows) {
  const frac = (s) => s.map((v) => (has(v) ? clamp(v / 100, 0, 1) : null));
  const [low, mid, high, total] = [rows.low, rows.mid, rows.high, rows.total].map(frac);
  const idx = distances.map((_, i) => i);
  const near = idx.filter((i) => distances[i] <= BASE.nearKm);
  const far = idx.filter((i) => distances[i] >= BASE.farKm[0] && distances[i] <= BASE.farKm[1]);
  const cover = near.filter((i) => has(low[i]) && has(mid[i]) && has(high[i])).map((i) => 1 - (1 - low[i]) * (1 - mid[i]) * (1 - high[i]));
  const blocks = far
    .filter((i) => has(low[i]))
    .map((i) => 1 - (1 - BASE.low * low[i]) * (has(mid[i]) ? 1 - BASE.mid * mid[i] : 1) * (has(high[i]) ? 1 - BASE.high * high[i] : 1));
  if (!cover.length || !blocks.length || !has(low[0])) return { value: null, grade: null };
  const canvas = mean(cover);
  const totals = near.map((i) => total[i]).filter(has);
  const [start, floor] = BASE.overcast;
  const t = totals.length ? mean(totals) : 0;
  const gaps = t <= start ? 1 : 1 - (1 - floor) * Math.min(1, (t - start) / (1 - start));
  const path_clear = 1 - (0.5 * Math.max(...blocks) + 0.5 * mean(blocks));
  const view = 1 - BASE.view * low[0];
  const value = Math.min(1, canvas / BASE.saturation) * gaps * path_clear * view;
  return { value, grade: countGe(value, BASE.grades), canvas, gaps, path_clear, view };
}

// ---- Skyglow 式（skyglow.py）-----------------------------------------------------------

const RINGS_KM = [120, 250, 380];
const RING_AZIMUTHS = [0, 45, 90, 135, 180, 225, 270, 315];
const DECKS = [
  ["high", 1.6, 1.0],
  ["mid", 1.2, 0.95],
  ["low", 0.8, 0.45],
];
const RIDGE = {
  mean: [0.552198, 0.161255, -2.367422, 2.797181, 0.592216, 0.440482, 0.102795],
  std: [3.094128, 4.104055, 1.6832, 2.09135, 1.012109, 0.334673, 0.303691],
  coef: [0.209356, 0.170426, 0.134162, 0.291155, 0.054547, -0.108413, -0.142713],
  intercept: 0.563571,
  probA: 2.661556,
  probB: 1.384075,
  thresholds: [1.1911, 1.2018, 1.2429, 1.3468, 1.4465],
};
const TO_GRADE = [0, 1, 2, 2, 3, 4];

const sigmoid = (x) => (x < -60 ? 0 : x > 60 ? 1 : 1 / (1 + Math.exp(-x)));
const logit = (p) => {
  const q = clamp(p, 0.012, 1 - 0.012);
  return Math.log(q / (1 - q));
};

function upstreamWeight(sunAz, az, km) {
  const d = Math.abs(mod(sunAz - az + 180, 360) - 180);
  return d < 80 ? Math.cos(rad(d) * 0.5) ** 2 * Math.exp(-km / 260) : 0;
}

/** 上游三圈里参与加权的点：[[距离 km, 方位 °]…]。 */
export const upstreamRings = (sunAz) => RINGS_KM.flatMap((d) => RING_AZIMUTHS.map((a) => [d, a])).filter(([d, a]) => upstreamWeight(sunAz, a, d) > 0);

/** samples：[[距离, 方位, 值]…]，观测点按距离 0、方位 0° 传入。 */
export function upstreamMean(sunAz, samples) {
  let num = 0;
  let den = 0;
  for (const [km, az, v] of samples) {
    if (!has(v)) continue;
    const w = upstreamWeight(sunAz, az, km);
    num += w * v;
    den += w;
  }
  return den > 0.2 ? num / den : null;
}

const SPECTRUM = Array.from({ length: 61 }, (_, i) => {
  const lam = 400 + 5 * i;
  const m = lam * 1e-9;
  const [h, c, k] = [6.62607015e-34, 2.99792458e8, 1.380649e-23];
  const planck = (2 * h * c * c) / m ** 5 / (Math.exp((h * c) / (m * k * 5778)) - 1);
  const g = (mu, s1, s2) => Math.exp(-0.5 * ((lam - mu) / (lam < mu ? s1 : s2)) ** 2);
  return [lam, planck * (0.821 * g(568.8, 46.9, 40.5) + 0.286 * g(530.9, 16.3, 31.1))];
});
const SPECTRUM_SUM = SPECTRUM.reduce((a, [, w]) => a + w, 0);

function airmass(elev, base) {
  if (elev >= 0) {
    const s = Math.max(Math.sin(rad(elev)), 0.005);
    return [Math.min(38 * Math.exp(-base / 7.5), 1 / s), Math.min(12 * Math.exp(-base / 1.4), 0.75 / s)];
  }
  const a = rad(-elev);
  const tangent = Math.max(0, base - (R_EARTH * a * a) / 2);
  return [38 * Math.exp(-tangent / 7.5), 12 * Math.exp(-tangent / 1.4)];
}

function deckLuminance(base, elev, aod) {
  const [ray, aer] = elev >= -0.05 && base <= 0.05 ? airmass(Math.max(elev, 0), 0.001) : airmass(elev, base);
  let total = 0;
  for (const [lam, w] of SPECTRUM) total += w * Math.exp(-(0.098 * (550 / lam) ** 4.1 * ray + aod * (550 / lam) ** 1.3 * aer));
  return total / SPECTRUM_SUM;
}

function canvasCurve(deck, pct) {
  const u = clamp(pct / 100, 0, 1);
  if (deck === "high") return 1 - Math.exp(-3.1 * u);
  if (deck === "mid") return (1 - Math.exp(-3.7 * u)) * (u > 0.94 ? 0.86 : 1);
  return 0.52 * (1 - Math.exp(-1.5 * u));
}

/** w：low/mid/high（%）、up（上游加权的 {low, mid}）、rh、precip、vis（m）、blh（m）、aod。 */
export function skyglow(w, elev) {
  if (!has(w.low) || !has(w.mid) || !has(w.high)) return { value: null, grade: null };
  const base = { high: 8.6, mid: 5.2, low: w.blh ? clamp(w.blh / 1000, 0.45, 2.2) : 1.2 };
  const aod = clamp(w.aod ?? 0.15, 0.02, 1.2);
  const aodUp = clamp(w.aod ?? aod, 0.02, 1.5);
  const decks = {};
  for (const [key, thick, weight] of DECKS) {
    const eff = base[key] + 0.45 * thick;
    const limit = -deg(Math.sqrt((2 * eff) / R_EARTH));
    const gate = 1 / (1 + Math.exp(-(elev - limit) / 0.7));
    decks[key] = [canvasCurve(key, w[key]) * weight * gate, deckLuminance(eff, elev, key === "low" ? aod : aodUp)];
  }
  const list = Object.values(decks);
  const total = list.reduce((a, [c]) => a + c, 0);
  const canvas = clamp(total > 1e-6 ? 1 - list.reduce((a, [c]) => a * (1 - c), 1) : 0, 0, 0.999);
  const light = clamp(total > 1e-6 ? list.reduce((a, [c, l]) => a + c * l, 0) / total : 0, 0, 1);

  const up = (key) => clamp((w.up[key] ?? w[key]) / 100, 0, 1);
  let horizon = 1 - 0.85 * sigmoid((up("low") - 0.62) / 0.1);
  horizon *= 1 - 0.25 * sigmoid((up("mid") - 0.85) / 0.08);
  horizon *= 1 - 0.3 * sigmoid((clamp(w.low / 100, 0, 1) - 0.8) / 0.08);
  horizon = clamp(horizon, 0.05, 1);

  const rh = w.rh ?? 60;
  const vis = has(w.vis) ? w.vis / 1000 : clamp(3.912 / ((aod / 1.4) * (1 - clamp(rh, 5, 99) / 100) ** -0.55 + 0.012), 1, 80);
  const precip = w.precip ?? 0;
  let purity = (0.62 + 0.38 * sigmoid((vis - 12) / 4)) * (1 - 0.28 * sigmoid((rh - 92) / 4));
  if (precip >= 0.05) purity *= precip < 0.6 ? 0.55 : 0.28;
  purity = clamp(purity, 0.05, 1);

  const x = [
    logit(canvas),
    logit(clamp(decks.high[0], 0, 0.999) * 1.6),
    Math.log(Math.max(light, 0.004)),
    logit(horizon),
    logit(purity),
    aod,
    precip >= 0.2 ? 1 : 0,
  ];
  const z = x.reduce((a, xi, i) => a + (RIDGE.coef[i] * (xi - RIDGE.mean[i])) / RIDGE.std[i], RIDGE.intercept);
  const value = clamp(z, -1, 6.5);
  return { value, grade: TO_GRADE[countGe(value, RIDGE.thresholds)], prob: sigmoid(RIDGE.probA * (value - RIDGE.probB)), canvas, light, horizon, purity };
}

// ---- sunsetglow 式（sunsetglow.py）------------------------------------------------------

const LAMBDAS = [650, 550, 450];
const KR = LAMBDAS.map((l) => 0.0116 * (550 / l) ** 4);
const KA = LAMBDAS.map((l) => (550 / l) ** 1.3);
const [X_MIN, X_MAX, DX, Z_MAX, DZ] = [-300, 700, 10, 13, 0.25];
const NX = Math.round((X_MAX - X_MIN) / DX) + 1;
const NZ = Math.round(Z_MAX / DZ) + 1;
const CLOUD_KM = 30;
const OFFSETS = Array.from({ length: 28 }, (_, i) => -10 + 2 * i); // 日落后（日出前）的分钟数
const GLOW_CUTS = [0.3, 1.0, 1.5, 2.0];

function isaLevel(p) {
  const z = (1 - (p / 1013.25) ** (1 / 5.25588)) / 2.25577e-5 / 1000;
  return [z, 15 - 6.5 * Math.min(z, 11)];
}

/** 气压层云量 [[hPa, %]…] → 按高度排好的 [[高度 km, 温度 °C, 云量 0–1]…]。 */
export function column(levels, t500, z500) {
  const [zIsa, tIsa] = isaLevel(500);
  const scale = z500 ? z500 / 1000 / zIsa : 1;
  const shift = has(t500) ? t500 - tIsa : 0;
  return levels
    .filter(([, c]) => has(c))
    .map(([p, c]) => {
      const [z, t] = isaLevel(p);
      return [z * scale, t + shift, clamp(c / 100, 0, 1)];
    })
    .sort((a, b) => a[0] - b[0]);
}

const cloudBeta = (t) => (t >= -15 ? 10 : t <= -38 ? 1 : 10 + ((t + 15) / -23) * (1 - 10));

function extinction(c, beta) {
  if (c <= 0 || beta <= 0) return 0;
  const t = 1 - Math.min(c, 1) * (1 - Math.exp(-beta * CLOUD_KM));
  return t <= 1e-12 ? beta : -Math.log(t) / CLOUD_KM;
}

function slabs(layers) {
  return Array.from({ length: NZ }, (_, k) => {
    const z = (k + 0.5) * DZ;
    for (let n = 0; n < layers.length; n++) {
      const [lz, temp, c] = layers[n];
      const lo = n > 0 ? (layers[n - 1][0] + lz) / 2 : lz - 0.2;
      const hi = n + 1 < layers.length ? (layers[n + 1][0] + lz) / 2 : lz + 0.5;
      if (lo <= z && z < hi) return [c, cloudBeta(temp) / Math.max(hi - lo, 0.3)];
    }
    return [0, 0];
  });
}

/** 截面：ext、cf 是 NX × NZ 的平均消光和云量。 */
function makeSection(xs, cols, aod) {
  const ext = new Float64Array(NX * NZ);
  const cf = new Float64Array(NX * NZ);
  const s = cols.map(slabs);
  for (let i = 0; i < NX; i++) {
    const x = X_MIN + i * DX;
    let j = xs.filter((v) => v <= x).length - 1;
    j = Math.min(Math.max(j, 0), xs.length - 2);
    const f = clamp((x - xs[j]) / (xs[j + 1] - xs[j]), 0, 1);
    for (let k = 0; k < NZ; k++) {
      const c = s[j][k][0] * (1 - f) + s[j + 1][k][0] * f;
      cf[i * NZ + k] = c;
      ext[i * NZ + k] = extinction(c, s[j][k][1] * (1 - f) + s[j + 1][k][1] * f);
    }
  }
  return { ext, cf, aod };
}

/** 到达 (x, z) 的阳光在三个波长上的透过率；被地面或厚云挡住时返回 null。 */
function sunTransmission(sec, x, z, depression) {
  const dx = depression - x / R_EARTH;
  let tauR = 0;
  let tauA = 0;
  let tauC = 0;
  for (let s = 5; ; s += 5) {
    const h = z - dx * s + (s * s) / (2 * R_EARTH);
    if (h <= 0) return null;
    if (h > 30 || s > 2500) break;
    tauR += Math.exp(-h / 8) * 5;
    tauA += Math.exp(-h) * 5;
    const k = Math.floor(h / DZ);
    if (k < NZ) {
      tauC += sec.ext[Math.min(roundEven((x + s - X_MIN) / DX), NX - 1) * NZ + k] * 5;
      if (tauC > 12) return null;
    }
  }
  tauA *= sec.aod;
  return KR.map((kr, i) => Math.exp(-(kr * tauR + KA[i] * tauA + tauC)));
}

/** 沿天空弧（太阳一侧地平线 → 天顶 → 背日一侧，1–179°，每 0.5°）看到的被照亮云的 RGB 亮度。 */
function render(sec, depression) {
  const field = new Array(NX * NZ);
  const pixels = [];
  for (let n = 0; n < 357; n++) {
    const ang = 1 + 0.5 * n;
    const dir = ang < 90 ? 1 : -1;
    const elev = ang < 90 ? rad(ang) : Math.PI - rad(ang);
    const [ce, se] = [Math.cos(elev), Math.sin(elev)];
    const acc = [0, 0, 0];
    let T = 1;
    let tauR = 0;
    let tauA = 0;
    let s = 0;
    while (T > 0.01) {
      const ds = s < 100 ? 1 : 2;
      s += ds;
      const xh = s * ce;
      const h = 0.002 + s * se + (xh * xh) / (2 * R_EARTH);
      const x = dir * xh;
      if (h > Z_MAX || x > X_MAX || x < X_MIN) break;
      tauR += Math.exp(-h / 8) * ds;
      tauA += Math.exp(-h) * ds;
      const i = roundEven((x - X_MIN) / DX);
      const k = Math.floor(h / DZ);
      const at = i * NZ + k;
      const e = sec.ext[at];
      if (e <= 0) continue;
      const hit = T * (1 - Math.exp(-e * ds));
      if (field[at] === undefined) field[at] = sec.cf[at] > 0.03 ? sunTransmission(sec, X_MIN + i * DX, k * DZ - 0.01, depression) : null;
      const light = field[at];
      if (light) for (let c = 0; c < 3; c++) acc[c] += hit * light[c] * Math.exp(-(KR[c] * tauR + KA[c] * tauA * sec.aod));
      T -= hit;
    }
    pixels.push(acc);
  }
  return pixels;
}

const luminance = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;

/** [亮度权重 0–1, 偏红程度 0–1] */
function pixelGlow(rgb) {
  const l = luminance(rgb);
  if (l <= 2e-4) return [0, 0];
  const [lo, hi] = [Math.log10(2e-4), Math.log10(1 / 30)];
  return [clamp((Math.log10(l) - lo) / (hi - lo), 0, 1), rgb[0] > 0 ? clamp((0.5 - rgb[2] / rgb[0]) / 0.45, 0, 1) : 0];
}

function hueName([r, g, b]) {
  if (r <= 0) return null;
  if (g / r > 0.8) return "金黄/白";
  if (g / r > 0.55) return "橙黄";
  if (g / r > 0.35) return "橙红";
  return b / r < 0.15 ? "深红" : "粉紫";
}

/** xs：各列的位置（km）；cols：各列的 column()；elevOf(偏移分钟) → 太阳高度（°）。 */
export function sunsetglow(xs, cols, aod, elevOf) {
  if (!cols.some((c) => c.length)) return { value: null, grade: null };
  const sec = makeSection(xs, cols, aod ?? 0.2);
  const step = OFFSETS[1] - OFFSETS[0];
  const frames = OFFSETS.map((m) => {
    const pixels = render(sec, rad(-elevOf(m)));
    let cover = 0;
    let best = -1;
    let peak = pixels[0];
    for (const p of pixels) {
      const [bright, sat] = pixelGlow(p);
      cover += bright * sat;
      const b = bright * luminance(p);
      if (b > best) [best, peak] = [b, p];
    }
    return { m, cover: cover / pixels.length, peak };
  });
  const value = frames.reduce((a, f) => a + f.cover * step, 0) / 6;
  const lit = frames.filter((f) => f.cover > 0.02);
  const top = frames.reduce((a, f) => (f.cover > a.cover ? f : a));
  return { value, grade: countGe(value, GLOW_CUTS), duration_min: lit.length * step, peak_min: lit.length ? top.m : null, hue: lit.length ? hueName(top.peak) : null };
}
