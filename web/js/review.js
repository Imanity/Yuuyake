// 回顾页：选一个日出 / 日落，地图上看各相机的实况（Claude 或人工打分）、当时的推测或误差；
// 点一台相机，回放那次的画面，看 Claude 的打分、各方法的推测和误差，以及这台相机近 30 天的记录。
// 推测和误差可以按「方法 × 气象模型」切换，也可以把六种放在一张表里比。
import { cameraLayer, createMap, gradeLine, mapTooltip } from "./map.js";
import {
  CONFIDENCE,
  EVENT_LONG,
  EVENT_NAMES,
  FACING,
  GRADE_HINTS,
  GRADE_NAMES,
  INTENSITY_NAMES,
  ISSUE_NAMES,
  LEAD_NAMES,
  VIEW_NAMES,
  api,
  clear,
  comboName,
  comboPicker,
  comboTable,
  dayLabel,
  el,
  errBadge,
  errColor,
  errLegend,
  errorBox,
  eventLabel,
  excludeReason,
  gradeBadge,
  gradeColor,
  gradeLegend,
  hoverTip,
  inkOn,
  invalidate,
  jstDayTime,
  jstTime,
  minutesLabel,
  post,
  seg,
  validCombo,
} from "./ui.js";

const MODES = [
  ["truth", "实况"],
  ["guess", "推测"],
  ["error", "误差"],
];
const TOP_N = 12;

export async function mount(root, params, nav) {
  const mapNode = el("div.map", { role: "region", "aria-label": "回顾地图" });
  const panel = el("aside.panel", { "aria-label": "回顾详情" }, el("p.loading", "加载中…"));
  clear(root, el("div.split", mapNode, panel));
  const map = createMap(mapNode);

  let dates, cameras;
  try {
    [{ dates }, { cameras }] = await Promise.all([api("/api/dates"), api("/api/cameras")]);
  } catch (err) {
    clear(panel, errorBox(err));
    return { unmount: () => map.remove() };
  }
  const camById = new Map(cameras.map((c) => [c.id, c]));
  const state = { date: null, event: null, camera: null, mode: "truth", combo: null, guessLead: null, showAll: false, review: null, detail: null, history: null, player: null };
  const meta = () => state.review?.methods;
  let token = 0;

  const layer = cameraLayer(map, cameras, {
    onSelect: (cam) => go({ camera: cam.id }, true),
    tooltip: (cam) => {
      const r = state.review?.byCam.get(cam.id);
      if (!r) return mapTooltip(cam, "没有数据");
      const t = r.truth;
      const g = guessOf(r);
      const lines = [t.usable === false ? "实况：画面看不清" : gradeLine(t.grade, "实况 "), g ? gradeLine(g.grade, `${comboName(meta(), state.combo, { short: true })} `) : "没有推测"];
      if (g?.error !== null && g?.error !== undefined) lines.push(`误差 ${g.error > 0 ? "+" : ""}${g.error}`);
      return mapTooltip(cam, lines.join(" · "));
    },
  });

  function defaults() {
    // 默认：最近一个已有打分的事件；都没有时用最近有画面的
    for (const want of ["labeled", "frames"]) {
      for (const d of dates) {
        for (const e of ["sunset", "sunrise"]) if (d[e][want] > 0) return { date: d.date, event: e };
      }
    }
    const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Tokyo" });
    return { date: today, event: "sunrise" };
  }

  function go(change, push = false) {
    const next = { date: state.date, event: state.event, camera: state.camera, mode: state.mode, m: state.combo, ...change };
    const m = next.m && meta() && next.m !== meta().default ? next.m : undefined;
    nav.set({ date: next.date, event: next.event, camera: next.camera || undefined, mode: next.mode === "truth" ? undefined : next.mode, m }, { push });
    apply(next);
  }

  async function apply(p) {
    const d = defaults();
    const date = /^\d{4}-\d{2}-\d{2}$/.test(p.date || "") ? p.date : d.date;
    const event = p.event === "sunrise" || p.event === "sunset" ? p.event : p.date ? "sunset" : d.event;
    const camera = p.camera && camById.has(p.camera) ? p.camera : null;
    const mode = MODES.some(([k]) => k === p.mode) ? p.mode : "truth";
    const eventChanged = date !== state.date || event !== state.event;
    const cameraChanged = camera !== state.camera;
    Object.assign(state, { date, event, camera, mode });
    const my = ++token;
    try {
      if (eventChanged || !state.review) {
        state.showAll = false;
        const r = await api(`/api/review?date=${date}&event=${event}`);
        if (my !== token) return;
        state.review = { ...r, byCam: new Map(r.cameras.map((c) => [c.camera_id, c])) };
      }
      state.combo = validCombo(meta(), p.m) ? p.m : meta().default;
      if (eventChanged || cameraChanged) state.guessLead = null;
      if (camera && (eventChanged || cameraChanged || !state.detail)) {
        state.player?.stop();
        const [detail, history] = await Promise.all([
          api(`/api/event?camera=${encodeURIComponent(camera)}&date=${date}&event=${event}`),
          state.history?.camera?.id === camera ? state.history : api(`/api/camera?id=${encodeURIComponent(camera)}`),
        ]);
        if (my !== token) return;
        state.detail = detail;
        state.history = history;
      }
      if (!camera) {
        state.player?.stop();
        state.detail = null;
      }
    } catch (err) {
      clear(panel, errorBox(err));
      return;
    }
    paintMap();
    layer.select(camera, { pan: cameraChanged });
    render();
  }

  /** 所选组合的推测（优先前一天的）。 */
  function guessOf(r, key = state.combo) {
    const g = r.guess?.["day-ahead"] || r.guess?.["same-day"];
    return g ? g.methods[key] ?? null : null;
  }

  function paintMap() {
    layer.update((cam) => {
      const r = state.review?.byCam.get(cam.id);
      if (!r) return { grade: null, dim: true };
      if (state.mode === "truth") {
        if (r.truth.usable === false) return { grade: null, dashed: true, order: -1 };
        return { grade: r.truth.grade, dim: r.truth.grade === null && !r.frames };
      }
      const g = guessOf(r);
      if (state.mode === "guess") return { grade: g?.grade ?? null, dim: !g };
      const e = g?.error;
      return e === null || e === undefined ? { grade: null, dim: true } : { fill: errColor(e, { forMap: true }), order: Math.abs(e) };
    });
  }

  function render() {
    clear(panel, controls(), state.camera ? cameraView() : overview());
  }

  // ---- 控件 -------------------------------------------------------------------

  function controls() {
    const idx = dates.findIndex((d) => d.date === state.date);
    const step = (dir) => {
      // 按时间先后在「日出、日落」之间跳，跳过没有数据的事件
      const seq = [];
      for (const d of [...dates].reverse()) for (const e of ["sunrise", "sunset"]) if (d[e].frames || d[e].labeled || d[e].guessed) seq.push([d.date, e]);
      const i = seq.findIndex(([d, e]) => d === state.date && e === state.event);
      const j = i === -1 ? (dir < 0 ? seq.length - 1 : 0) : i + dir;
      if (seq[j]) go({ date: seq[j][0], event: seq[j][1] }, true);
    };
    const select = el(
      "select",
      { "aria-label": "日期", onchange: (e) => go({ date: e.target.value }, true), style: { flex: "1 1 auto", minWidth: "0", font: "inherit", padding: "5px 8px", borderRadius: "8px", border: "1px solid var(--line)", background: "var(--surface)", color: "var(--text)" } },
      (idx === -1 ? [{ date: state.date, sunrise: {}, sunset: {} }, ...dates] : dates).map((d) =>
        el("option", { value: d.date, selected: d.date === state.date }, dayLabel(d.date)),
      ),
    );
    return el(
      "section.controls",
      el("div.head", el("h2", "回顾"), el("span.small.muted", "实况来自 Claude 打分，人工打分优先")),
      el(
        "div.row",
        { style: { flexWrap: "nowrap" } },
        el("button.btn", { type: "button", "aria-label": "上一个", title: "上一个日出或日落", onclick: () => step(-1) }, "‹"),
        select,
        el("button.btn", { type: "button", "aria-label": "下一个", title: "下一个日出或日落", onclick: () => step(1) }, "›"),
        seg(
          ["sunrise", "sunset"].map((e) => [e, EVENT_NAMES[e]]),
          state.event,
          (e) => go({ event: e }, true),
          "日出或日落",
        ),
      ),
      el("div.row", el("span.small.muted", "地图显示"), seg(MODES, state.mode, (m) => go({ mode: m }), "地图显示")),
      state.mode === "truth" ? null : comboPicker(meta(), state.combo, (key) => go({ m: key })),
      state.mode === "error" ? errLegend({ forMap: true }) : gradeLegend({ forMap: true, extra: el("span", "· 虚线圈 = 看不清") }),
    );
  }

  // ---- 总览（没选相机时） ---------------------------------------------------------

  function overview() {
    const rows = state.review.cameras.map((r) => ({ r, cam: camById.get(r.camera_id), g: guessOf(r) })).filter((x) => x.cam);
    const withFrames = rows.filter((x) => x.r.frames > 0).length;
    const labeled = rows.filter((x) => x.r.truth.source).length;
    const unusable = rows.filter((x) => x.r.truth.usable === false).length;
    const counts = [0, 1, 2, 3, 4].map((g) => rows.filter((x) => x.r.truth.grade === g).length);
    const errs = rows.map((x) => x.g?.error).filter((e) => e !== null && e !== undefined);
    const mae = errs.length ? errs.reduce((a, e) => a + Math.abs(e), 0) / errs.length : null;
    rows.sort((a, b) => (b.r.truth.grade ?? -1) - (a.r.truth.grade ?? -1) || (b.g?.grade ?? -1) - (a.g?.grade ?? -1) || a.cam.name.localeCompare(b.cam.name, "ja"));
    const shown = state.showAll ? rows : rows.slice(0, TOP_N);
    return el(
      "div",
      el(
        "section",
        el("h3", `${eventLabel(state.date, state.event)}的情况`),
        withFrames || labeled
          ? [
              el("p.small", `有画面 ${withFrames} 台 · 已打分 ${labeled} 台${unusable ? ` · 其中看不清 ${unusable} 台` : ""}`),
              labeled ? el("div.row", counts.map((n, g) => (n ? el("span.row", { style: { gap: "4px" } }, gradeBadge(g, { label: false }), el("span.small", `${GRADE_NAMES[g]} ${n} 台`)) : null))) : null,
              mae !== null
                ? el("p.small", `「${comboName(meta(), state.combo)}」与实况平均差 `, el("b", `${mae.toFixed(1)} 级`), `（${errs.length} 台，优先比前一天的推测）`)
                : el("p.small.muted", "这次还没有能对比的推测和实况。"),
            ]
          : el("p.muted", "这次没有采集到画面，也没有打分。"),
        labeled === 0 && withFrames ? el("p.small.muted", "Claude 每天 23:40（日本时间）给当天采集的画面打分，打分后这里会显示实况。") : null,
      ),
      compareSection(rows),
      el(
        "section",
        el("h3", "各相机"),
        el(
          "div.tablewrap",
          el(
            "table",
            el("thead", el("tr", el("th", "相机"), el("th", "实况"), el("th", { title: comboName(meta(), state.combo) }, "推测"), el("th.num", "误差"))),
            el(
              "tbody",
              shown.map(({ r, cam, g }) =>
                el(
                  "tr",
                  { style: { cursor: "pointer" }, tabindex: 0, onclick: () => go({ camera: cam.id }, true), onkeydown: (e) => e.key === "Enter" && go({ camera: cam.id }, true), class: r.truth.source ? null : "dim" },
                  el("td", cam.name),
                  el("td", r.truth.usable === false ? el("span.small.muted", "看不清") : gradeBadge(r.truth.grade, { label: false })),
                  el("td", gradeBadge(g?.grade, { label: false })),
                  el("td.num", errBadge(g?.error)),
                ),
              ),
            ),
          ),
        ),
        rows.length > TOP_N ? el("button.btn.link", { type: "button", onclick: () => ((state.showAll = !state.showAll), render()) }, state.showAll ? "收起" : `显示全部 ${rows.length} 台`) : null,
      ),
    );
  }

  /** 三种推测这次各差多少：每格是各相机误差绝对值的平均，点格子切换地图和表格用的组合。 */
  function compareSection(rows) {
    const m = meta();
    const stats = (key) => {
      const errs = rows.map((x) => guessOf(x.r, key)?.error).filter((e) => e !== null && e !== undefined);
      return errs.length ? { mae: errs.reduce((a, e) => a + Math.abs(e), 0) / errs.length, bias: errs.reduce((a, e) => a + e, 0) / errs.length, n: errs.length } : null;
    };
    const keys = m.methods.flatMap((x) => m.models.map((y) => `${x.key}.${y.key}`));
    const all = Object.fromEntries([...keys, m.naive.key].map((k) => [k, stats(k)]));
    if (!Object.values(all).some(Boolean)) return null;
    const best = Math.min(...keys.map((k) => all[k]?.mae ?? Infinity));
    const cell = (key) => {
      const x = all[key];
      if (!x) return el("span.muted", "—");
      const bias = x.bias > 0.05 ? "偏高" : x.bias < -0.05 ? "偏低" : "不偏";
      return el("span", { title: `${comboName(m, key)}：平均差 ${x.mae.toFixed(2)} 级，整体${bias}（${x.n} 台）` }, x.mae === best ? el("b", x.mae.toFixed(1)) : x.mae.toFixed(1));
    };
    return el(
      "section",
      el("h3", "三种推测，这次谁更准"),
      comboTable(m, cell, { selected: state.mode === "truth" ? null : state.combo, onPick: (key) => go({ m: key, mode: state.mode === "truth" ? "error" : state.mode }), label: "各推测与实况的平均差", column: "平均差（级）" }),
      el("p.small.muted", `每格是推测和实况平均差几级，越小越好；粗体最好。只看云量的对照组：${all[m.naive.key] ? all[m.naive.key].mae.toFixed(1) + " 级" : "—"}。点格子在地图上看它的误差。单次事件样本很少，长期比较看`, el("a", { href: "#/board" }, "看板"), "。"),
    );
  }

  // ---- 单台相机 -----------------------------------------------------------------

  function cameraView() {
    const d = state.detail;
    const cam = d.camera;
    const evs = state.history?.events || [];
    const i = evs.findIndex((e) => e.date === state.date && e.event === state.event);
    const older = i === -1 ? null : evs[i + 1];
    const newer = i <= 0 ? null : evs[i - 1];
    return el(
      "div",
      el(
        "section.detail",
        el(
          "div.head",
          el(
            "div",
            el("h2", cam.name),
            el(
              "p.small.muted",
              [
                cam.volcano,
                FACING[cam.facing] ? `相机${FACING[cam.facing]}${cam.facing_confidence === "confirmed" ? "" : "（推算）"}` : null,
                cam.profile?.unsure
                  ? "相机档案没看清（抽到的画面在雾里或太暗）"
                  : cam.profile
                    ? `天空约 ${cam.profile.sky_pct}% · ${VIEW_NAMES[cam.profile.view] || cam.profile.view}`
                    : null,
                excludeReason(cam) ? `不计入准确度（${excludeReason(cam)}）` : null,
              ]
                .filter(Boolean)
                .join(" · "),
            ),
          ),
          el("button.btn.ghost", { type: "button", "aria-label": "关闭", onclick: () => go({ camera: null }, true) }, "✕"),
        ),
        el(
          "div.row",
          { style: { justifyContent: "space-between", flexWrap: "nowrap", margin: "6px 0 8px" } },
          el("button.btn", { type: "button", disabled: !older, title: "这台相机的上一次", onclick: () => older && go({ date: older.date, event: older.event }, true) }, "‹"),
          el("b", { title: EVENT_LONG[state.event] }, `${dayLabel(state.date)}${EVENT_NAMES[state.event]}`),
          el("button.btn", { type: "button", disabled: !newer, title: "这台相机的下一次", onclick: () => newer && go({ date: newer.date, event: newer.event }, true) }, "›"),
        ),
        frames(d),
      ),
      truthSection(d),
      humanSection(d),
      guessSection(d),
      historySection(cam),
      el(
        "p.small.row",
        cam.page_url ? el("a", { href: cam.page_url, target: "_blank", rel: "noopener" }, "气象厅相机页 ↗") : null,
        el("a", { href: `#/guess?camera=${encodeURIComponent(cam.id)}` }, "看这里的最新推测 →"),
      ),
    );
  }

  function frames(d) {
    // 只换地图显示方式或刷新打分时，保留正在看的那一帧
    const key = `${d.camera.id}|${d.date}|${d.event}`;
    if (state.playerKey === key && state.playerNode) return state.playerNode;
    state.player?.stop();
    state.player = null;
    state.playerKey = key;
    state.playerNode = buildFrames(d);
    return state.playerNode;
  }

  function buildFrames(d) {
    if (!d.frames.length) return el("div.player", el("div.empty.placeholder", "这次没有采集到画面"));
    if (!d.frames.some((f) => f.url))
      return el("div.player", el("div.empty.placeholder", `原图只保留 ${d.retention_days} 天，这次的画面已删除；打分和推测仍保留。`));
    const list = d.frames;
    const claudeTs = new Set(d.claude?.frames || []);
    const peakTs = d.claude && d.claude.peak_frame >= 0 ? d.claude.frames[d.claude.peak_frame] : null;
    let idx = peakTs ? list.findIndex((f) => f.ts_utc === peakTs) : -1;
    if (idx === -1) idx = list.reduce((best, f, i) => (Math.abs(f.minutes - 8) < Math.abs(list[best].minutes - 8) ? i : best), 0);
    const img = el("img.frame", { alt: `${d.camera.name} 的画面` });
    const missing = el("div.empty.placeholder", { hidden: true }, "这张原图已删除");
    const meta = el("div.meta");
    const range = el("input", { type: "range", min: 0, max: list.length - 1, value: idx, "aria-label": "选择画面" });
    const playBtn = el("button.btn", { type: "button", "aria-label": "播放" }, "▶");
    const ticks = el(
      "div.ticks",
      { "aria-hidden": "true" },
      list.map((f, i) =>
        claudeTs.has(f.ts_utc) ? el("span" + (f.ts_utc === peakTs ? ".peak" : ""), { style: { left: `calc(8px + (100% - 16px) * ${list.length > 1 ? i / (list.length - 1) : 0})` } }) : null,
      ),
    );
    let timer = null;
    const show = (i) => {
      idx = i;
      range.value = i;
      const f = list[i];
      if (f.url) {
        img.src = f.url;
        img.hidden = false;
        missing.hidden = true;
      } else {
        img.hidden = true;
        missing.hidden = false;
      }
      const marks = [f.ts_utc === peakTs ? "Claude 认为最好看的一帧" : claudeTs.has(f.ts_utc) ? "Claude 看过这帧" : null, f.frozen ? "画面没有更新" : null].filter(Boolean);
      clear(meta, `${jstTime(f.ts_utc)} · ${minutesLabel(f.minutes, d.event)} · 太阳高度 ${f.sun_elev_deg}°`, marks.length ? ` · ${marks.join(" · ")}` : "", ` · 第 ${i + 1}/${list.length} 张`);
    };
    const stop = () => {
      if (timer) clearInterval(timer);
      timer = null;
      playBtn.textContent = "▶";
      playBtn.setAttribute("aria-label", "播放");
    };
    const play = () => {
      if (timer) return stop();
      if (idx >= list.length - 1) show(0);
      playBtn.textContent = "❚❚";
      playBtn.setAttribute("aria-label", "暂停");
      timer = setInterval(() => (idx >= list.length - 1 ? stop() : show(idx + 1)), 400);
    };
    range.addEventListener("input", () => {
      stop();
      show(Number(range.value));
    });
    playBtn.addEventListener("click", play);
    img.addEventListener("load", () => {
      // 第一张出来后再预读其余的
      for (const f of list) if (f.url) new Image().src = f.url;
    }, { once: true });
    state.player = { stop };
    show(idx);
    return el(
      "div.player",
      img,
      missing,
      el("div.bar", playBtn, el("div", { style: { position: "relative", flex: "1", paddingTop: "8px" } }, ticks, range)),
      meta,
      claudeTs.size ? el("p.small.muted", "滑条上方的点是 Claude 打分时看的帧，橙色的是它认为最好看的一帧。") : null,
    );
  }

  function truthSection(d) {
    const c = d.claude;
    if (!c)
      return el("section", el("h3", "Claude 打分"), el("p.small.muted", d.frames.length ? "还没有打分（每天 23:40 给当天的画面打分）。" : "没有画面，无法打分。"));
    const strip = (c.per_frame_grade || []).map((g, i) =>
      hoverTip(
        el("span.grade", { style: { background: gradeColor(g), color: inkOn(gradeColor(g)), cursor: "default", outline: i === c.peak_frame ? "2px solid var(--text)" : null } }, `${g}`),
        () => el("div", `${jstTime(c.frames[i])} 的这一帧：${g} 级 · ${GRADE_NAMES[g]}`),
      ),
    );
    return el(
      "section",
      el("h3", "Claude 打分"),
      c.usable
        ? el("div.row", gradeBadge(c.grade, { big: true }), el("span.small.muted", CONFIDENCE[c.confidence] || ""), c.terrain_alpenglow ? el("span.tag", "山体被染红（不计入）") : null)
        : el("p", el("b", "画面看不清，"), "这次不计入准确度。"),
      c.usable ? el("p.small.muted", GRADE_HINTS[c.grade]) : null,
      c.usable && c.colored_cloud_pct != null
        ? el("p.small", `染色的云约占天空 ${c.colored_cloud_pct}% · 颜色${INTENSITY_NAMES[c.color_intensity] ?? "—"} · 云量约 ${c.cloud_cover_pct}%`)
        : null,
      strip.length ? el("div.row", { style: { gap: "4px" } }, el("span.small.muted", "逐帧："), strip) : null,
      (c.issues || []).length ? el("div", (c.issues || []).map((i) => el("span.tag", ISSUE_NAMES[i] || i))) : null,
      c.notes ? el("p.small", el("span.muted", "Claude 的说明（英文）："), c.notes) : null,
      (c.fixes || []).length ? el("p.small.muted", `程序按规则改过（英文）：${c.fixes.join("；")}`) : null,
      (c.warnings || []).length ? el("p.small.muted", `前后不一致（英文）：${c.warnings.join("；")}`) : null,
      el("p.small.muted", `${c.model} · ${c.prompt_version} · ${jstDayTime(c.created_utc)}`),
    );
  }

  function humanSection(d) {
    const auth = nav.auth;
    const h = d.human;
    const box = el("section", el("h3", "人工打分"));
    if (h) box.append(el("p.small", "已打分：", h.usable ? gradeBadge(h.grade) : el("b", "看不清"), el("span.muted", ` · ${jstDayTime(h.created_utc)}`), h.notes ? ` · ${h.notes}` : ""));
    if (!auth.enabled) {
      box.append(el("p.small.muted", "人工打分还没有开放。"));
      return box;
    }
    if (!auth.loggedIn) {
      box.append(el("p.small.muted", "人工打分比 Claude 更准，用来校对 Claude。", el("button.btn.link", { type: "button", onclick: () => auth.open() }, "登录"), "后可以打分。"));
      return box;
    }
    if (!d.frames.some((f) => f.url)) {
      box.append(el("p.small.muted", "画面已删除，无法再打分。"));
      return box;
    }
    const notes = el("input", { type: "text", maxlength: 300, placeholder: "备注（可不填）", style: { width: "100%" }, "aria-label": "备注" });
    const msg = el("p.small", { role: "status" });
    const save = async (grade, usable = true) => {
      msg.textContent = "保存中…";
      try {
        await post("/api/label", { camera: d.camera.id, date: d.date, event: d.event, grade, usable, notes: notes.value });
        invalidate("/api/");
        state.detail = null;
        state.review = null;
        state.history = null;
        await apply({ date: state.date, event: state.event, camera: state.camera, mode: state.mode, m: state.combo });
      } catch (err) {
        if (err.status === 401) auth.loggedOut();
        msg.textContent = err.message;
      }
    };
    box.append(
      el("p.small.muted", "看完上面的回放，选你认为的等级（以最好看的一刻为准）："),
      el(
        "div.row",
        { style: { gap: "6px" } },
        [0, 1, 2, 3, 4].map((g) =>
          el(
            "button.btn",
            { type: "button", title: GRADE_HINTS[g], onclick: () => save(g), style: { background: gradeColor(g), color: inkOn(gradeColor(g)), borderColor: "transparent", fontWeight: 700 } },
            `${g} ${GRADE_NAMES[g]}`,
          ),
        ),
        el("button.btn", { type: "button", onclick: () => save(null, false) }, "看不清"),
      ),
      el("div", { style: { marginTop: "6px" } }, notes),
      msg,
    );
    return box;
  }

  function guessSection(d) {
    const g = d.guess;
    const m = d.methods;
    const leads = ["day-ahead", "same-day"].filter((l) => g[l]);
    const truth = d.truth.grade;
    if (!leads.length) return el("section", el("h3", "当时的推测"), el("p.small.muted", "这次没有推测（推测从 2026-12-12 开始发布）。"));
    const lead = leads.includes(state.guessLead) ? state.guessLead : leads[0];
    const cur = g[lead];
    const cell = (key) => {
      const v = cur.methods[key];
      if (!v) return el("span.muted", "—");
      return el("span.row", gradeBadge(v.grade, { label: false }), truth !== null && v.grade !== null ? errBadge(v.error) : null);
    };
    const naive = cur.methods[m.naive.key];
    return el(
      "section",
      el("h3", "当时的推测"),
      el(
        "div.row",
        seg(leads.map((l) => [l, LEAD_NAMES[l]]), lead, (l) => ((state.guessLead = l), render()), "提前量"),
        el("span.small.muted", `${jstDayTime(cur.issued_utc)} 发布，提前 ${Math.round(cur.lead_h)} 小时${cur.kind === "backfill" ? "（事后补算）" : ""}`),
      ),
      comboTable(m, cell, { selected: state.combo, onPick: (key) => go({ m: key }) }),
      el(
        "p.small.muted",
        `只看云量（对照）：${naive?.grade ?? "—"} 级${naive && truth !== null && naive.grade !== null ? `，误差 ${naive.error > 0 ? "+" : ""}${naive.error}` : ""} · 标定模型：待上线。`,
        truth === null ? "还没有实况，误差待打分后显示。" : `实况 ${truth} 级；误差 = 推测 − 实况，正数表示推测偏高。`,
      ),
      d.guesses.length > 2
        ? el(
            "details",
            el("summary.small", `全部 ${d.guesses.length} 次推测（${comboName(m, state.combo)}）`),
            el(
              "table",
              el("thead", el("tr", el("th", "发布"), el("th.num", "提前"), el("th", "等级"))),
              el("tbody", d.guesses.map((x) => el("tr", el("td", jstDayTime(x.issued_utc)), el("td.num", `${Math.round(x.lead_h)} 小时`), el("td", gradeBadge(x.methods[state.combo]?.grade, { label: false }))))),
            ),
          )
        : null,
    );
  }

  function historySection(cam) {
    const evs = state.history?.events || [];
    if (!evs.length) return el("section", el("h3", "近 30 天"), el("p.small.muted", "还没有记录。"));
    const byKey = new Map(evs.map((e) => [`${e.date}:${e.event}`, e]));
    const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Tokyo" });
    const first = evs[evs.length - 1].date;
    const days = [];
    for (let t = Date.parse(today); days.length < 30; t -= 86400000) {
      const day = new Date(t).toISOString().slice(0, 10);
      days.unshift(day);
      if (day <= first && days.length >= 7) break;
    }
    const grid = el("div.heat", { style: { gridTemplateColumns: `36px repeat(${days.length}, minmax(0, 1fr))` }, role: "grid", "aria-label": "近 30 天的实况" });
    for (const e of ["sunrise", "sunset"]) {
      grid.append(el("span.lab", EVENT_NAMES[e]));
      for (const day of days) {
        const x = byKey.get(`${day}:${e}`);
        const grade = x?.truth?.grade;
        const sel = day === state.date && e === state.event;
        const cell = el("span.cell" + (grade === null || grade === undefined ? ".nodata" : "") + (sel ? ".sel" : ""), {
          role: "gridcell",
          tabindex: x ? 0 : null,
          style: grade !== null && grade !== undefined ? { background: gradeColor(grade) } : x?.frames ? { boxShadow: "inset 0 0 0 1px var(--axis)" } : null,
          onclick: x ? () => go({ date: day, event: e }, true) : null,
          onkeydown: x ? (ev) => ev.key === "Enter" && go({ date: day, event: e }, true) : null,
        });
        hoverTip(cell, () =>
          el(
            "div",
            el("b", `${dayLabel(day)}${EVENT_NAMES[e]}`),
            el("br"),
            !x
              ? "没有记录"
              : [
                  x.truth.usable === false ? "实况：看不清" : `实况：${grade ?? "未打分"}${grade !== null && grade !== undefined ? " 级" : ""}`,
                  el("br"),
                  `本站基线推测：${x.guess_grade ?? "—"}${x.guess_grade !== null && x.guess_grade !== undefined ? " 级" : ""}`,
                  x.error !== null && x.error !== undefined ? ` · 误差 ${x.error > 0 ? "+" : ""}${x.error}` : "",
                  el("br"),
                  `画面 ${x.frames} 张${x.frames && !x.frames_kept ? "（已删除）" : ""}`,
                ],
          ),
        );
        grid.append(cell);
      }
    }
    grid.append(el("span"), ...days.map((day, i) => el("span.dates", { style: { textAlign: "center" } }, i === 0 || i === days.length - 1 || day.endsWith("-01") ? dayLabel(day, { week: false }) : "")));
    const labeled = evs.filter((e) => e.truth.grade !== null && e.truth.grade !== undefined);
    const errs = evs.map((e) => e.error).filter((e) => e !== null && e !== undefined);
    return el(
      "section",
      el("h3", "近 30 天"),
      grid,
      el(
        "p.small.muted",
        `有打分 ${labeled.length} 次`,
        labeled.length ? ` · 2 级以上 ${labeled.filter((e) => e.truth.grade >= 2).length} 次` : "",
        errs.length ? ` · 本站基线推测平均差 ${(errs.reduce((a, e) => a + Math.abs(e), 0) / errs.length).toFixed(1)} 级` : "",
        "。点格子切换。",
      ),
      nav.auth.loggedIn ? flagControl(cam) : null,
    );
  }

  function flagControl(cam) {
    const box = el("input", { type: "checkbox", checked: cam.include !== false });
    const msg = el("span.small.muted", { role: "status" });
    box.addEventListener("change", async () => {
      try {
        await post("/api/camera-flag", { camera: cam.id, include: box.checked, note: "" });
        invalidate("/api/");
        msg.textContent = "已保存";
      } catch (err) {
        box.checked = !box.checked;
        msg.textContent = err.message;
      }
    });
    return el("label.row.small", { style: { marginTop: "8px" } }, box, "这台相机参与准确度统计（手动设置优先于相机档案）", msg);
  }

  await apply(params);
  return {
    update: (p) => apply(p),
    unmount: () => {
      state.player?.stop();
      map.remove();
    },
  };
}

