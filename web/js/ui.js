// 共用：DOM 小工具、等级与误差的颜色和文字、时间格式、提示框、接口请求。
// 颜色经 dataviz 校验（见 docs/DESIGN.md「网页 · 颜色」）：等级 0 为中性灰，1–4 为单色相橙红渐深；
// 误差是蓝（推测偏低）— 灰 — 红（推测偏高）的发散色，旁边总写着带符号的数字。

export const GRADE_NAMES = ["没有", "微弱", "一般", "明显", "壮观"];
export const GRADE_HINTS = [
  "云没有被染色：晴空、阴天或云一直是灰白色",
  "少量云带一点淡淡的颜色，不注意就会错过",
  "一部分天空（约 1–3 成）的云明显染色",
  "大片云（约 3–6 成）被染成鲜艳的橙、红或粉色",
  "大半个有云的天空被染成浓烈的红、紫或深橙色",
];
const GRADE_LIGHT = ["#c2c2c2", "#f19a52", "#e2722a", "#c4511a", "#8c330b"];
const GRADE_DARK = ["#474747", "#9a3a0e", "#c8541a", "#e8742c", "#f7a463"];
const ERR_LIGHT = { "-2": "#1b64be", "-1": "#84b9f3", 0: "#efefef", 1: "#f19a97", 2: "#c8302f" };
const ERR_DARK = { "-2": "#6aabf1", "-1": "#1b64be", 0: "#303030", 1: "#a33a39", 2: "#f07a7a" };

export const EVENT_NAMES = { sunrise: "早上", sunset: "傍晚" };
export const EVENT_LONG = { sunrise: "日出（朝焼け）", sunset: "日落（夕焼け）" };
export const FACING = { east: "朝东", south: "朝南", west: "朝西", north: "朝北" };
export const ISSUE_NAMES = {
  night_or_infrared: "夜间或红外画面",
  fog_or_cloud_at_camera: "相机在雾或云里",
  drops_or_snow_on_lens: "镜头有水滴或积雪",
  overexposed_or_sun_glare: "过曝或太阳眩光",
  too_dark: "太暗",
  little_or_no_sky: "几乎看不到天空",
  camera_moved_or_zoomed: "相机转动或变焦",
  haze_or_poor_visibility: "有霾或能见度差",
  blurry_or_low_quality: "模糊或画质差",
  other: "其他",
};
export const VIEW_NAMES = { wide: "广角", normal: "普通", telephoto: "长焦" };
export const PROFILE_REASONS = { little_sky: "天空太少", telephoto: "长焦", poor_quality: "画质差" };
export const INTENSITY_NAMES = ["无", "淡或金色", "明显", "浓烈"];
/** 相机为什么不参与统计（一句话），参与时返回 null。 */
export function excludeReason(cam) {
  if (cam.include) return null;
  if (cam.include_manual) return "手动关掉";
  const r = cam.profile?.reasons || [];
  return r.length ? `相机档案：${r.map((x) => PROFILE_REASONS[x] || x).join("、")}` : null;
}
export const CONFIDENCE = { low: "把握不大", medium: "比较确定", high: "很确定" };
export const LEAD_NAMES = { "day-ahead": "前一天推测", "same-day": "当天推测" };

const dark = () => window.matchMedia("(prefers-color-scheme: dark)").matches;

/** 地图底图总是浅色，标记一律用浅色方案；页面元素随系统深浅色。 */
export function gradeColor(g, { forMap = false } = {}) {
  if (g === null || g === undefined) return null;
  return (forMap || !dark() ? GRADE_LIGHT : GRADE_DARK)[g];
}

export function errColor(e, { forMap = false } = {}) {
  const k = Math.max(-2, Math.min(2, e));
  return (forMap || !dark() ? ERR_LIGHT : ERR_DARK)[k];
}

export function errLegend({ forMap = false } = {}) {
  return el(
    "div.legend",
    { role: "list", "aria-label": "误差图例" },
    [-2, -1, 0, 1, 2].map((e) => {
      const bg = errColor(e, { forMap });
      return el("span", { role: "listitem" }, el("span.err", { style: { background: bg, color: inkOn(bg) } }, e > 0 ? `+${e}` : e < 0 ? `−${-e}` : "0"));
    }),
    el("span", "推测减实况：蓝色偏低，红色偏高"),
  );
}

function lum(hex) {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = c.map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** 底色上对比度更高的文字色。 */
export function inkOn(hex) {
  const L = lum(hex);
  return (L + 0.05) / 0.0597 >= 1.05 / (L + 0.05) ? "#191919" : "#ffffff";
}

// ---- DOM ----------------------------------------------------------------------

/** el("div.cls", {attrs}, children…)；children 可以是字符串、节点、数组或空。 */
export function el(spec, attrs, ...children) {
  if (attrs === null || typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs)) {
    children.unshift(attrs);
    attrs = {};
  }
  const [tag, ...classes] = spec.split(".");
  const node = document.createElement(tag || "div");
  if (classes.length) node.className = classes.join(" ");
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
    else if (k === "dataset") Object.assign(node.dataset, v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : String(c));
  }
}

export function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  append(node, children);
  return node;
}

export function clear(node, ...children) {
  node.replaceChildren();
  append(node, children);
  return node;
}

// ---- 徽标 ---------------------------------------------------------------------

export function gradeBadge(g, { big = false, label = true, placeholder = "—" } = {}) {
  if (g === null || g === undefined) return el("span.grade.none" + (big ? ".big" : ""), placeholder);
  const bg = gradeColor(g);
  return el(
    "span.grade" + (big ? ".big" : ""),
    { style: { background: bg, color: inkOn(bg) }, title: `${g} 级 · ${GRADE_NAMES[g]}：${GRADE_HINTS[g]}` },
    label ? `${g} 级 · ${GRADE_NAMES[g]}` : `${g}`,
  );
}

export function errBadge(e) {
  if (e === null || e === undefined) return el("span.muted", "—");
  const bg = errColor(e);
  const text = e > 0 ? `+${e}` : e < 0 ? `−${-e}` : "0";
  const hint = e > 0 ? `推测比实况高 ${e} 级` : e < 0 ? `推测比实况低 ${-e} 级` : "推测和实况一致";
  return el("span.err", { style: { background: bg, color: inkOn(bg) }, title: hint }, text);
}

export function gradeLegend({ forMap = false, extra } = {}) {
  return el(
    "div.legend",
    { role: "list", "aria-label": "火烧云指数图例" },
    GRADE_NAMES.map((n, g) =>
      el("span", { role: "listitem", title: GRADE_HINTS[g] }, [
        el("span.grade", { style: { background: gradeColor(g, { forMap }), color: inkOn(gradeColor(g, { forMap })) } }, `${g}`),
        " ",
        n,
      ]),
    ),
    extra,
  );
}

/** 分段按钮：options [[值, 文字]]。 */
export function seg(options, value, onPick, label) {
  return el(
    "div.seg",
    { role: "group", "aria-label": label },
    options.map(([k, name]) => el("button", { type: "button", "aria-pressed": String(k === value), onclick: () => onPick(k) }, name)),
  );
}

// ---- 方法 × 气象模型 -----------------------------------------------------------
// 键是「方法.模型」：yuuyake.ecmwf_ifs、skyglow.ecmwf_ifs……；清单（名字、默认）由接口里的 methods 给出。
// 现在只有一个气象模型：按钮和名字里都不出现模型，表格只有一列。

export function validCombo(meta, key) {
  if (!meta || !key) return false;
  const [m, x] = key.split(".");
  return meta.methods.some((k) => k.key === m) && meta.models.some((k) => k.key === x);
}

export function comboName(meta, key, { short = false } = {}) {
  if (key === meta.naive?.key) return meta.naive.name;
  if (key === meta.calibrated?.key) return meta.calibrated.name;
  const [m, x] = key.split(".");
  const mm = meta.methods.find((k) => k.key === m);
  if (meta.models.length === 1) return mm?.name ?? m;
  const xx = meta.models.find((k) => k.key === x);
  return `${mm?.name ?? m}${short ? " " : " · "}${xx?.name ?? x}`;
}

/** 分段按钮：方法；有多个气象模型时再加一排模型。 */
export function comboPicker(meta, key, onPick) {
  const [method, model] = key.split(".");
  return el(
    "div.combo",
    el("div.row", el("span.small.muted", "方法"), seg(meta.methods.map((m) => [m.key, m.name]), method, (m) => onPick(`${m}.${model}`), "推测方法")),
    meta.models.length > 1 && el("div.row", el("span.small.muted", "模型"), seg(meta.models.map((m) => [m.key, m.name]), model, (x) => onPick(`${method}.${x}`), "气象模型")),
  );
}

/** 表里的组合（方法 × 气象模型），不含云量对照等额外项。 */
export function comboKeys(meta) {
  return meta.methods.flatMap((m) => meta.models.map((x) => `${m.key}.${x.key}`));
}

/** 行是方法、列是气象模型的小表；cell(key) 给格子内容，点格子可以切换当前组合。只有一个模型时列名用 column。 */
export function comboTable(meta, cell, { selected = null, onPick = null, label = "各方法的推测", column = "推测" } = {}) {
  return el(
    "div.tablewrap",
    el(
      "table.combo-table",
      { "aria-label": label },
      el("thead", el("tr", el("th", "方法"), meta.models.map((x) => el("th", meta.models.length > 1 ? x.name : column)))),
      el(
        "tbody",
        meta.methods.map((m) =>
          el(
            "tr",
            el("td", m.name),
            meta.models.map((x) => {
              const key = `${m.key}.${x.key}`;
              const pick = onPick ? () => onPick(key) : null;
              return el(
                "td" + (key === selected ? ".sel" : "") + (pick ? ".pick" : ""),
                { tabindex: pick ? 0 : null, title: pick ? `切换到 ${comboName(meta, key)}` : null, onclick: pick, onkeydown: pick ? (e) => e.key === "Enter" && pick() : null },
                cell(key),
              );
            }),
          ),
        ),
      ),
    ),
  );
}

export function placeholder(title, text) {
  return el("div.placeholder", el("b", title), " · ", text);
}

// ---- 时间 ---------------------------------------------------------------------

const JST = { timeZone: "Asia/Tokyo" };
const fmtTime = new Intl.DateTimeFormat("zh-CN", { ...JST, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const fmtDay = new Intl.DateTimeFormat("zh-CN", { ...JST, month: "numeric", day: "numeric" });
const fmtWeek = new Intl.DateTimeFormat("zh-CN", { ...JST, weekday: "short" });

export const jstTime = (iso) => (iso ? fmtTime.format(new Date(iso)) : "—");
export const jstDay = (iso) => (iso ? fmtDay.format(new Date(iso)) : "—");
export const jstDayTime = (iso) => (iso ? `${jstDay(iso)} ${jstTime(iso)}` : "—");

/** "2026-12-13" → "12/13（周日）" */
export function dayLabel(day, { week = true } = {}) {
  const [y, m, d] = day.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d, 3));
  return `${m}/${d}` + (week ? `（${fmtWeek.format(dt)}）` : "");
}

export function relDay(day) {
  const today = new Date().toLocaleDateString("sv-SE", JST);
  const diff = Math.round((Date.parse(day) - Date.parse(today)) / 86400000);
  return { 0: "今天", 1: "明天", 2: "后天", "-1": "昨天" }[diff] ?? null;
}

export function eventLabel(day, event) {
  const rel = relDay(day);
  return `${rel ? rel + " " : ""}${dayLabel(day, { week: !rel })}${EVENT_NAMES[event]}`;
}

export function minutesLabel(m, event) {
  const word = event === "sunrise" ? "日出" : "日落";
  if (Math.abs(m) < 0.5) return `${word}时刻`;
  return m < 0 ? `${word}前 ${Math.round(-m)} 分` : `${word}后 ${Math.round(m)} 分`;
}

export const pct = (x) => (x === null || x === undefined ? "—" : `${Math.round(x * 100)}%`);

// ---- 提示框 -------------------------------------------------------------------

const tip = () => document.getElementById("tooltip");

export function showTip(evt, content) {
  const t = tip();
  clear(t, content);
  t.hidden = false;
  const pad = 14;
  const { innerWidth: W, innerHeight: H } = window;
  const r = t.getBoundingClientRect();
  let x = evt.clientX + pad;
  let y = evt.clientY + pad;
  if (x + r.width > W - 8) x = evt.clientX - r.width - pad;
  if (y + r.height > H - 8) y = evt.clientY - r.height - pad;
  t.style.left = `${Math.max(8, x)}px`;
  t.style.top = `${Math.max(8, y)}px`;
}

export function hideTip() {
  tip().hidden = true;
}

/** 给节点挂上悬停提示；content 可以是函数。触屏上点按也会显示。 */
export function hoverTip(node, content) {
  const show = (e) => showTip(e, typeof content === "function" ? content() : content);
  node.addEventListener("pointermove", show);
  node.addEventListener("pointerleave", hideTip);
  return node;
}

// ---- 接口 ---------------------------------------------------------------------

const cache = new Map();

export async function api(path, { fresh = false, ttl = 60_000 } = {}) {
  const hit = cache.get(path);
  if (!fresh && hit && Date.now() - hit.t < ttl) return hit.p;
  const p = fetch(path, { headers: { Accept: "application/json" }, credentials: "same-origin" }).then(async (r) => {
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(body.error || `请求失败（${r.status}）`), { status: r.status });
    return body;
  });
  cache.set(path, { t: Date.now(), p });
  p.catch(() => cache.delete(path));
  return p;
}

export function invalidate(prefix = "") {
  for (const k of cache.keys()) if (k.startsWith(prefix)) cache.delete(k);
}

export async function post(path, data) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(data),
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(body.error || `请求失败（${r.status}）`), { status: r.status });
  return body;
}

export function errorBox(err) {
  return el("div.placeholder", { role: "alert" }, "加载失败：", err.message || String(err));
}
