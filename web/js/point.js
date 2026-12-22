// 单点推测：在浏览器里直接向 Open-Meteo 取数，并在本机算出三种方法的指数。选的位置不发给本站服务器。
// 取点、选运行、取哪些变量与服务器版（forecast/issue.py、models.py、config/forecast.toml）一致，见 tests/test_point.py。
// 不碰 DOM；fetch 和当前时刻可以传入，方便测试。
import { baseline, column, destination, roundEven, roundTo, skyglow, sunEvent, sunPosition, sunsetglow, upstreamMean, upstreamRings } from "./glow.js";

export const CONFIG = {
  distances: [0, 25, 50, 100, 200, 300],
  section: [-300, -200, -150, -100, -50, 0, 50, 100, 150, 200, 300, 400, 500, 600, 700],
  nearKm: 50,
  farGrid: 0.5,
  aodGrid: 0.4,
  levels: [1000, 925, 850, 700, 600, 500, 400, 300, 250, 200],
  near: { model: "ecmwf_ifs", cycleH: 6, lagH: 7, grid: 0.1 },
  far: { model: "ecmwf_ifs025", cycleH: 6, lagH: 9, grid: 0.25 },
};
const SINGLE_RUNS_URL = "https://single-runs-api.open-meteo.com/v1/forecast";
const AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality";
const NEAR_VARS = ["cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "relative_humidity_2m", "precipitation", "visibility", "boundary_layer_height"];
const LEVEL_VARS = [...CONFIG.levels.map((p) => `cloud_cover_${p}hPa`), "temperature_500hPa", "geopotential_height_500hPa"];
const FAR_VARS = ["cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", ...CONFIG.levels.filter((p) => p !== 1000).map((p) => `cloud_cover_${p}hPa`)];
const AOD = "aerosol_optical_depth";
const HOUR = 3600000;
const MIN = 60000;
const GLOW_SHIFT_MIN = 15; // sunsetglow 式的云场取日落后（日出前）15 分钟
const TIMEOUT_MS = 30000;

/** 只在日本一带推测，[南, 北, 西, 东]：北纬 30° 以南的岛屿（与那国到南鸟岛）和以北的本土（对马到择捉）分成两块。 */
const AREAS = [
  [20, 30, 122.5, 154.5],
  [30, 46, 128.3, 149],
];
export const inArea = (lat, lon) => AREAS.some(([s, n, w, e]) => lat >= s && lat <= n && lon >= w && lon <= e);

export class PointError extends Error {
  /** kind：limit（额度用完）、network（连不上）、data（没有数据） */
  constructor(kind, message) {
    super(message);
    this.kind = kind;
  }
}

/** 从 now 起接下来的一次日出或日落：{event_date, event}。 */
export function nextEvent(lat, lon, now = Date.now()) {
  for (let k = 0; k < 3; k++) {
    const event_date = new Date(now + (9 + 24 * k) * HOUR).toISOString().slice(0, 10);
    for (const event of ["sunrise", "sunset"]) if (sunEvent(event_date, event, lat, lon) > now) return { event_date, event };
  }
  return null;
}

/** now 时可用的最新一次运行；back=1 再往前一个周期。 */
export function runFor(spec, now, back = 0) {
  const cycle = spec.cycleH * HOUR;
  return Math.floor((now - spec.lagH * HOUR) / cycle) * cycle - back * cycle;
}

/** 现在用的是哪一次运行；同一次运行里重复推测同一处，结果不变。 */
export const latestRun = (now = Date.now()) => `${runFor(CONFIG.near, now)}/${runFor(CONFIG.far, now)}`;

/** 按格子去重的取点集合；snap 时请求格子中心。 */
class PointSet {
  constructor(grid, snap = false) {
    Object.assign(this, { grid, snap, index: new Map(), points: [] });
  }
  add([lat, lon]) {
    const [a, b] = [roundEven(lat / this.grid), roundEven(lon / this.grid)];
    const key = `${a},${b}`;
    if (!this.index.has(key)) {
      this.index.set(key, this.points.length);
      this.points.push(this.snap ? [roundTo(a * this.grid, 4), roundTo(b * this.grid, 4)] : [lat, lon]);
    }
    return this.index.get(key);
  }
}

function plan(lat, lon, az) {
  const sets = { near: new PointSet(CONFIG.near.grid), levels: new PointSet(CONFIG.far.grid), far: new PointSet(CONFIG.farGrid, true), aod: new PointSet(CONFIG.aodGrid, true) };
  const along = (x) => destination(lat, lon, x >= 0 ? az : (az + 180) % 360, Math.abs(x));
  const ref = (feed, at) => [feed, sets[feed].add(at)];
  sets.aod.add([lat, lon]);
  return {
    sets,
    path: CONFIG.distances.map((d) => ref(d <= CONFIG.nearKm ? "near" : "far", along(d))),
    section: CONFIG.section.map((x) => ref(Math.abs(x) <= CONFIG.nearKm ? "levels" : "far", along(x))),
    rings: upstreamRings(az).map(([d, a]) => [d, a, ref("far", destination(lat, lon, a, d))]),
  };
}

// ---- 取数 ---------------------------------------------------------------------------

async function getJson(base, query, { fetchImpl, signal }) {
  const url = `${base}?${Object.entries(query).map(([k, v]) => `${k}=${v}`).join("&")}`;
  let res, doc;
  try {
    res = await fetchImpl(url, { signal, credentials: "omit", referrerPolicy: "no-referrer" });
    doc = await res.json();
  } catch (err) {
    if (signal?.aborted && signal.reason?.name !== "TimeoutError") throw err; // 换了位置，旧请求作废
    throw new PointError("network", "连不上 Open-Meteo，请检查网络后重试。");
  }
  if (res.status === 429) {
    const why = String(doc?.reason || "").toLowerCase();
    const when = why.includes("dai") ? "今天的" : why.includes("hour") ? "这一小时的" : "这一分钟的";
    throw new PointError("limit", `你的网络${when} Open-Meteo 免费额度用完了，过一会儿再试。`);
  }
  if (res.status >= 500) throw new PointError("network", "Open-Meteo 暂时出错，请稍后重试。");
  if (!res.ok || doc?.error) throw new PointError("data", "Open-Meteo 没有这个位置或时刻的数据。");
  return Array.isArray(doc) ? doc : [doc];
}

const coords = (points) => ({ latitude: points.map((p) => p[0].toFixed(4)).join(","), longitude: points.map((p) => p[1].toFixed(4)).join(",") });

/** 逐时序列 → at(变量, 点, 时刻)：相邻两个整点之间线性插值。edge 为真时一边缺测就用另一边。 */
function series(docs, { edge = false } = {}) {
  const t0 = Date.parse(`${docs[0].hourly.time[0]}Z`);
  return (name, i, when) => {
    const s = docs[i]?.hourly?.[name];
    const offset = (when - t0) / HOUR;
    const k = Math.floor(offset);
    if (!s || k < 0 || k + 1 >= s.length) return null;
    const [a, b] = [s[k] ?? null, s[k + 1] ?? null];
    if (a === null || b === null) return edge ? (a ?? b) : null;
    return a + (b - a) * (offset - k);
  };
}

/** 取一组点的一次运行；最新一次还取不到时退回上一次，都取不到时返回 null（按缺测处理）。 */
async function singleRun(spec, points, vars, last, ctx) {
  for (const back of [0, 1]) {
    const run = runFor(spec, ctx.now, back);
    const start = new Date(run).toISOString().slice(0, 16);
    const query = { ...coords(points), hourly: vars.join(","), models: spec.model, run: start, forecast_hours: Math.ceil((last - run) / HOUR) + 2, timezone: "GMT" };
    try {
      const docs = await getJson(SINGLE_RUNS_URL, query, ctx);
      if (docs.length !== points.length || docs[0].hourly?.time?.[0] !== start) throw new PointError("data", "Open-Meteo 返回的数据对不上。");
      return { run, at: series(docs) };
    } catch (err) {
      if (err.kind !== "data") throw err;
    }
  }
  return null;
}

/** 气溶胶只影响两个对照组，而且有常用值可以代替：取不到时返回 null，不让整个推测失败。 */
async function aerosol(points, t, ctx) {
  const day = (ms) => new Date(ms).toISOString().slice(0, 10);
  const pad = (GLOW_SHIFT_MIN + 5) * MIN + HOUR;
  try {
    return series(await getJson(AIR_QUALITY_URL, { ...coords(points), hourly: AOD, start_date: day(t - pad), end_date: day(t + pad), timezone: "GMT" }, ctx), { edge: true });
  } catch (err) {
    if (err.kind) return null;
    throw err;
  }
}

// ---- 推测 ---------------------------------------------------------------------------

/**
 * 推测一个位置的一次日出 / 日落。返回值的 values、extras 与 /api/guess 里每台相机的格式相同：
 * {event_utc, values: {"方法.ecmwf_ifs": [指数, 等级]}, extras: {…分项}, run_utc, aerosol}。
 */
export async function guessPoint({ lat, lon, event_date, event }, { signal, now = Date.now(), fetchImpl = (...a) => fetch(...a) } = {}) {
  const t = sunEvent(event_date, event, lat, lon);
  if (t === null) throw new PointError("data", "这一天这里没有日出或日落。");
  const sun = sunPosition(t, lat, lon);
  const p = plan(lat, lon, sun.azimuth);
  const abort = new AbortController(); // 一个请求失败时，其余的也不用等了
  const ctx = { now, fetchImpl, signal: AbortSignal.any([abort.signal, AbortSignal.timeout(TIMEOUT_MS), ...(signal ? [signal] : [])]) };
  const last = t + (GLOW_SHIFT_MIN + 5) * MIN;
  let near, levels, far, aod;
  try {
    [near, levels, far, aod] = await Promise.all([
      singleRun(CONFIG.near, p.sets.near.points, NEAR_VARS, last, ctx),
      singleRun(CONFIG.far, p.sets.levels.points, LEVEL_VARS, last, ctx),
      singleRun(CONFIG.far, p.sets.far.points, FAR_VARS, last, ctx),
      aerosol(p.sets.aod.points, t, ctx),
    ]);
  } catch (err) {
    abort.abort();
    throw err;
  }
  if (!near) throw new PointError("data", "Open-Meteo 现在没有可用的 ECMWF 数据，请稍后重试。");

  const feeds = { near, levels, far };
  const at = ([feed, i], name, when = t) => feeds[feed]?.at(name, i, when) ?? null;
  const aodNow = aod ? aod(AOD, 0, t) : null;
  const sign = event === "sunset" ? 1 : -1;

  const rows = Object.fromEntries(
    [["low", "cloud_cover_low"], ["mid", "cloud_cover_mid"], ["high", "cloud_cover_high"], ["total", "cloud_cover"]].map(([k, name]) => [k, p.path.map((r) => roundTo(at(r, name), 1))]),
  );
  const here = p.path[0];
  const cloud = Object.fromEntries(["low", "mid", "high"].map((k) => [k, at(here, `cloud_cover_${k}`)]));
  const up = Object.fromEntries(["low", "mid"].map((k) => [k, upstreamMean(sun.azimuth, [[0, 0, cloud[k]], ...p.rings.map(([d, a, r]) => [d, a, at(r, `cloud_cover_${k}`)])])]));
  const results = {
    yuuyake: baseline(CONFIG.distances, rows),
    skyglow: skyglow({ ...cloud, up, rh: at(here, "relative_humidity_2m"), precip: at(here, "precipitation"), vis: at(here, "visibility"), blh: at(here, "boundary_layer_height"), aod: aodNow }, sun.elevation),
    sunsetglow: levels ? section(p, at, aodNow, t, sign, lat, lon) : { value: null, grade: null },
  };

  const model = CONFIG.near.model;
  const values = {};
  const extras = {};
  for (const [method, { value, grade, ...parts }] of Object.entries(results)) {
    values[`${method}.${model}`] = [value, grade];
    if (value !== null) extras[`${method}.${model}`] = parts;
  }
  return { event_utc: new Date(t).toISOString(), values, extras, run_utc: new Date(near.run).toISOString(), aerosol: aodNow !== null };
}

function section(p, at, aod, t, sign, lat, lon) {
  const when = t + sign * GLOW_SHIFT_MIN * MIN;
  const obs = p.section[CONFIG.section.indexOf(0)];
  const t500 = at(obs, "temperature_500hPa", when);
  const z500 = at(obs, "geopotential_height_500hPa", when);
  const cols = p.section.map((r) => column(CONFIG.levels.map((hpa) => [hpa, at(r, `cloud_cover_${hpa}hPa`, when)]), t500, z500));
  const good = cols.map((_, i) => i).filter((i) => cols[i].length);
  if (!good.length) return { value: null, grade: null };
  // 缺测的列沿用最近一列有数据的
  const dist = (i, j) => Math.abs(CONFIG.section[i] - CONFIG.section[j]);
  const filled = cols.map((c, i) => (c.length ? c : cols[good.reduce((a, j) => (dist(j, i) < dist(a, i) ? j : a))]));
  return sunsetglow(CONFIG.section, filled, aod, (m) => sunPosition(t + sign * m * MIN, lat, lon).elevation);
}
