// 推测页：地图上是最新一次推测里某个日出 / 日落的火烧云指数，右侧（窄屏在下方）是排行和单个地点的说明。
// 三种方法（本站基线、Skyglow 式、sunsetglow 式）可以切换，都用 ECMWF 的数据算；
// 等级都换算成同一套 0–4 级，排行按所选组合自己的指数排。
// 点地图上的任意位置，可以推测那里：由浏览器直接向 Open-Meteo 取数并计算（point.js），不经过本站服务器。
import { distanceKm, sunEvent } from "./glow.js";
import { cameraLayer, createMap, gradeLine, mapTooltip, pointPin } from "./map.js";
import { guessPoint, inArea, latestRun, nextEvent } from "./point.js";
import {
  EVENT_LONG,
  FACING,
  api,
  clear,
  comboKeys,
  comboName,
  comboPicker,
  comboTable,
  dayLabel,
  el,
  errorBox,
  eventLabel,
  gradeBadge,
  gradeLegend,
  jstDayTime,
  jstTime,
  pct,
  placeholder,
  validCombo,
} from "./ui.js";

const CANVAS_SATURATION = 0.6; // 与 forecast/baseline.py 一致
const GAPS_FLOOR = 0.35; // 与 forecast/baseline.py 的 OVERCAST 一致：满天云时的最低系数
const TOP_N = 12;
const pointCache = new Map(); // 算过的位置：同一位置、同一次日出日落、同一次模式运行不重复取数

export async function mount(root, params, nav) {
  const mapNode = el("div.map.pick", { role: "region", "aria-label": "推测地图" });
  const panel = el("aside.panel", { "aria-label": "推测详情" }, el("p.loading", "加载中…"));
  clear(root, el("div.split", mapNode, panel));
  const map = createMap(mapNode);

  let guess, cameras;
  try {
    [guess, { cameras }] = await Promise.all([api("/api/guess"), api("/api/cameras")]);
  } catch (err) {
    clear(panel, errorBox(err));
    return { unmount: () => map.remove() };
  }
  const camById = new Map(cameras.map((c) => [c.id, c]));
  const meta = guess.methods;
  const state = { group: null, camera: null, at: null, combo: meta.default, showAll: false };
  let point = null; // 点选位置的推测：{at, event_date, event, status: "loading" | "ok" | "error" | "outside", ev, message, abort}
  const val = (ev, key = state.combo) => ev?.values?.[key] ?? [null, null];
  const gradeOf = (ev, key) => val(ev, key)[1];
  const layer = cameraLayer(map, cameras, {
    onSelect: (cam) => setCamera(cam.id, true),
    tooltip: (cam) => {
      const ev = current()?.byCam.get(cam.id);
      return mapTooltip(cam, ev ? `${gradeLine(gradeOf(ev), "推测 ")} · ${jstTime(ev.event_utc)}` : "这次没有推测");
    },
  });

  const groups = (guess.groups || []).map((g) => ({ ...g, key: `${g.event_date}:${g.event}`, byCam: new Map(g.events.map((e) => [e.camera_id, e])) }));
  const current = () => groups.find((g) => g.key === state.group);

  const pin = pointPin(map, (lat, lon) => setPoint([lat, lon]));

  const params_ = () => ({ g: state.group, camera: state.camera || undefined, at: state.at?.join(","), m: state.combo === meta.default ? undefined : state.combo });

  function setCamera(id, push = false) {
    state.camera = id;
    state.at = null;
    runPoint();
    nav.set(params_(), { push });
    layer.select(id, { pan: true });
    render();
  }

  function setPoint(at) {
    state.at = at && roundAt(at);
    state.camera = null;
    layer.select(null);
    nav.set(params_(), { push: true });
    runPoint();
    render();
  }

  /** 按当前的位置和所选的日出 / 日落推测；换了位置就取消还没取完的请求。 */
  function runPoint() {
    point?.abort?.abort();
    point = null;
    if (!state.at) return paintPin();
    const [lat, lon] = state.at;
    const grp = current();
    const ahead = grp && sunEvent(grp.event_date, grp.event, lat, lon) > Date.now();
    const target = ahead ? { event_date: grp.event_date, event: grp.event } : nextEvent(lat, lon);
    const me = { at: state.at, ...target, status: "outside" };
    point = me;
    if (inArea(lat, lon)) {
      const key = [lat, lon, target.event_date, target.event, latestRun()].join();
      me.ev = pointCache.get(key);
      me.status = me.ev ? "ok" : "loading";
      if (!me.ev) {
        me.abort = new AbortController();
        guessPoint({ lat, lon, ...target }, { signal: me.abort.signal })
          .then(
            (ev) => {
              if (ev.aerosol) pointCache.set(key, ev); // 缺数据的结果不记，下次再取
              Object.assign(me, { status: "ok", ev });
            },
            (err) => {
              if (point === me && !err.kind) console.error(err);
              Object.assign(me, { status: "error", message: err.kind ? err.message : "计算时出错了，请稍后重试。" });
            },
          )
          .then(() => {
            if (point !== me) return;
            paintPin();
            render();
          });
      }
    }
    paintPin();
  }

  function paintPin() {
    if (!point) return pin.hide();
    const g = point.ev ? gradeOf(point.ev) : null;
    const text = { loading: "正在推测…", error: "没有推测出来", outside: "这里推测不了" }[point.status] ?? gradeLine(g, "推测 ");
    pin.show(point.at, { grade: g, text });
  }

  function setCombo(key) {
    state.combo = key;
    nav.set(params_());
    paint();
    paintPin();
    render();
  }

  function paint() {
    const grp = current();
    layer.update((cam) => {
      const ev = grp?.byCam.get(cam.id);
      return { grade: gradeOf(ev) ?? null, dim: !ev };
    });
  }

  function apply(p) {
    const fallback = groups.find((g) => g.upcoming) || groups[groups.length - 1];
    state.group = groups.some((g) => g.key === p.g) ? p.g : fallback?.key ?? null;
    state.camera = p.camera && camById.has(p.camera) ? p.camera : null;
    state.at = state.camera ? null : parseAt(p.at);
    state.combo = validCombo(meta, p.m) ? p.m : meta.default;
    paint();
    layer.select(state.camera);
    runPoint();
    render();
  }

  function render() {
    const grp = current();
    clear(
      panel,
      header(grp),
      state.camera ? detail(grp, camById.get(state.camera)) : point ? pointDetail(grp) : null,
      grp ? ranking(grp) : el("p.muted", "还没有推测。第一次推测发布后，这里会显示各地的火烧云指数。"),
      el(
        "section",
        el("h3", "之后会有"),
        placeholder("标定模型", "等实况打分攒够（约 4–6 周）后，用它校准推测，这里可以切换查看"),
        el("div", { style: { height: "6px" } }),
        placeholder("全国网格", "目前每天只推测 91 处相机位置，别处要点地图单独算；之后再铺满全国"),
        el("div", { style: { height: "6px" } }),
        placeholder("卫星云图", "规划中：叠加当下的云，用来临场判断"),
      ),
    );
  }

  function header(grp) {
    const chips = el(
      "div.chips",
      { role: "group", "aria-label": "选择日出或日落" },
      groups.map((g) =>
        el(
          "button",
          {
            type: "button",
            "aria-pressed": String(g.key === state.group),
            onclick: () => {
              state.group = g.key;
              nav.set(params_(), { push: true });
              apply(params_());
            },
          },
          eventLabel(g.event_date, g.event),
          g.upcoming ? null : el("span.muted", "（已过）"),
        ),
      ),
    );
    const good = grp ? grp.events.filter((e) => (gradeOf(e) ?? 0) >= 2).length : 0;
    const missing = grp && !grp.events.some((e) => gradeOf(e) !== null && gradeOf(e) !== undefined);
    return el(
      "section.controls",
      el("div.head", el("div", el("h2", "火烧云推测"), el("p.small.muted", guess.issued_utc ? `${jstDayTime(guess.issued_utc)} 更新 · 下次 ${jstTime(guess.next_issue_utc)}` : "还没有发布过推测"))),
      chips,
      el("p.small.muted", "点地图上的任意位置，可以推测那里的火烧云指数。"),
      groups.length ? comboPicker(meta, state.combo, setCombo) : null,
      grp && missing
        ? el("p.small", `这次发布没有「${comboName(meta, state.combo)}」的推测（新加的方法从下一次发布开始才有，或这次没取到数据），请换一种看看。`)
        : grp
        ? el(
            "p.small",
            `${eventLabel(grp.event_date, grp.event)}，按「${comboName(meta, state.combo)}」，${grp.events.length} 处里 `,
            el("b", `${good} 处`),
            ` 推测在 2 级（一般）以上。时间 ${jstTime(grp.first_utc)}–${jstTime(grp.last_utc)}（日本时间）。`,
          )
        : null,
      gradeLegend({ forMap: true }),
    );
  }

  function ranking(grp) {
    const sorted = [...grp.events].sort((a, b) => (val(b)[0] ?? -Infinity) - (val(a)[0] ?? -Infinity));
    const items = state.showAll ? sorted : sorted.slice(0, TOP_N);
    const list = el(
      "ul.rank",
      { role: "listbox", "aria-label": "推测排行" },
      items.map((ev) => {
        const cam = camById.get(ev.camera_id);
        if (!cam) return null;
        return el(
          "li",
          { role: "option", "aria-selected": String(ev.camera_id === state.camera), tabindex: 0, onclick: () => setCamera(ev.camera_id, true), onkeydown: (e) => e.key === "Enter" && setCamera(ev.camera_id, true) },
          gradeBadge(gradeOf(ev), { label: false }),
          el("span.name", { title: cam.name }, cam.name),
          el("span.time", jstTime(ev.event_utc)),
        );
      }),
    );
    return el(
      "section",
      el("h3", state.showAll ? `全部 ${grp.events.length} 处` : "指数最高的地方"),
      list,
      grp.events.length > TOP_N
        ? el("button.btn.link", { type: "button", onclick: () => ((state.showAll = !state.showAll), render()) }, state.showAll ? "只看前几名" : `显示全部 ${grp.events.length} 处`)
        : null,
    );
  }

  /** 一个地点一次日出 / 日落的推测：时间、所选方法的等级和分项、三种方法对比。 */
  function verdict(ev, event_date, event) {
    const all = comboKeys(meta).map((k) => gradeOf(ev, k)).filter((g) => g !== null && g !== undefined);
    const spread = all.length > 1 ? Math.max(...all) - Math.min(...all) : null;
    return [
      el("p.small", `${dayLabel(event_date)} ${EVENT_LONG[event]} ${jstTime(ev.event_utc)}`),
      el("div.row", gradeBadge(gradeOf(ev), { big: true }), el("span.small.muted", comboName(meta, state.combo))),
      factors(state.combo, ev, event),
      el("h3", "三种推测"),
      comboTable(meta, (key) => gradeBadge(gradeOf(ev, key), { label: false }), { selected: state.combo, onPick: setCombo }),
      el(
        "p.small.muted",
        spread === null ? "" : spread <= 1 ? "几种推测大体一致。" : `几种推测最多相差 ${spread} 级，说明这次不好判断。`,
        "点格子切换；方法说明见",
        el("a", { href: "#/about" }, "说明页"),
        "。",
      ),
    ];
  }

  function pointDetail(grp) {
    const [lat, lon] = point.at;
    const near = cameras.map((c) => [distanceKm(lat, lon, c.lat, c.lon), c]).sort((a, b) => a[0] - b[0])[0];
    const body = {
      outside: () => el("p.muted", "只能推测日本一带，请在日本附近选一个位置。"),
      loading: () => el("p.muted", "正在取数据并计算，通常要几秒…"),
      error: () => [el("p", point.message), el("button.btn", { type: "button", onclick: () => (runPoint(), render()) }, "重试")],
      ok: () => [
        verdict(point.ev, point.event_date, point.event),
        point.ev.aerosol ? null : el("p.small.muted", "这次没取到气溶胶数据，两个对照组按常见值估算。"),
        near && near[0] <= 100
          ? el("p.small", "最近的相机：", el("button.btn.link", { type: "button", onclick: () => setCamera(near[1].id, true) }, near[1].name), `（约 ${Math.max(1, Math.round(near[0]))} 公里）`)
          : null,
      ],
    }[point.status]();
    return el(
      "section.detail",
      { "aria-live": "polite" },
      el(
        "div.head",
        el("div", el("h2", "你选的位置"), el("p.small.muted.tnum", `北纬 ${lat.toFixed(2)}° · 东经 ${lon.toFixed(2)}°`)),
        el("button.btn.ghost", { type: "button", "aria-label": "关闭", onclick: () => setPoint(null) }, "✕"),
      ),
      grp && point.status !== "outside" && (grp.event_date !== point.event_date || grp.event !== point.event)
        ? el("p.small.muted", "上面选中的那次已经过了，这里推测的是接下来的一次。")
        : null,
      body,
      point.status === "outside" ? null : el("p.small.muted", "由你的浏览器直接向 Open-Meteo 取数并计算，位置不会发给本站服务器。"),
    );
  }

  function detail(grp, cam) {
    const ev = grp?.byCam.get(cam.id);
    const thumb = cam.latest_frame?.url
      ? el("figure", { style: { margin: "0" } }, el("img.thumb", { src: cam.latest_frame.url, alt: `${cam.name} 最近的画面`, loading: "lazy" }), el("figcaption.small.muted", `最近一次画面 · ${jstDayTime(cam.latest_frame.ts_utc)}`))
      : el("div.placeholder", "暂时没有这台相机的画面");
    return el(
      "section.detail",
      el(
        "div.head",
        el("div", el("h2", cam.name), el("p.small.muted", [cam.volcano, FACING[cam.facing] ? `相机${FACING[cam.facing]}` : null].filter(Boolean).join(" · "))),
        el("button.btn.ghost", { type: "button", "aria-label": "关闭", onclick: () => setCamera(null, true) }, "✕"),
      ),
      ev
        ? [
            verdict(ev, grp.event_date, grp.event),
            ev.truth?.grade !== null && ev.truth?.grade !== undefined
              ? el("p.small", "实况（", ev.truth.source === "human" ? "人工" : "Claude", "打分）：", gradeBadge(ev.truth.grade))
              : null,
          ]
        : el("p.muted", "这次没有这台相机的推测。"),
      thumb,
      el(
        "p.small.row",
        el("a", { href: `#/review?camera=${encodeURIComponent(cam.id)}` }, "回顾这台相机拍到的 →"),
        cam.page_url ? el("a", { href: cam.page_url, target: "_blank", rel: "noopener" }, "气象厅相机页 ↗") : null,
      ),
    );
  }

  apply(params);
  return {
    update: apply,
    unmount: () => {
      point?.abort?.abort();
      point = null;
      map.remove();
    },
  };
}

/** 位置取到 0.01°（约 1 公里）：比模式格点细得多，又不用把精确位置发出去。 */
const roundAt = (at) => at.map((x) => Math.round(x * 100) / 100);

function parseAt(text) {
  const at = String(text ?? "").split(",").map(Number);
  return text && at.length === 2 && Math.abs(at[0]) <= 90 && Math.abs(at[1]) <= 180 ? roundAt(at) : null;
}

/** 所选方法的分项：用 4 格表示好坏，不显示云量数值。 */
function factors(combo, ev, event) {
  const method = combo.split(".")[0];
  const p = ev?.extras?.[combo];
  if (!p) return el("p.small.muted", "这种方法这次没有结果（气象模型的数据缺失）。");
  const part = (k, f = (x) => x) => (p[k] === null || p[k] === undefined ? null : f(p[k]));
  if (method === "sunsetglow") {
    const word = event === "sunrise" ? ["日出前", "日出后"] : ["日落后", "日落前"];
    const when = (m) => (m === null || m === undefined ? "—" : m >= 0 ? `${word[0]} ${m} 分` : `${word[1]} ${-m} 分`);
    return el(
      "ul.small",
      { "aria-label": "sunsetglow 式的推测细节" },
      el("li", "云会发光多久：", p.duration_min ? `约 ${p.duration_min} 分钟` : "几乎不发光"),
      el("li", "最好看的时刻：", p.duration_min ? when(p.peak_min) : "—"),
      el("li", "颜色偏：", p.hue || "—"),
    );
  }
  const rows =
    method === "skyglow"
      ? [
          ["有云当「画布」", "低、中、高三层云按高度和是否还照得到太阳加权", part("canvas")],
          ["太阳方向地平线没被低云挡住", "太阳一侧几百公里内的低云多，阳光就进不来", part("horizon")],
          ["空气通透", "能见度、湿度、降水和气溶胶：越通透颜色越干净", part("purity")],
        ]
      : [
          ["高处有云当「画布」", "中高云被低角度的阳光从下面照亮才会变色；没有云就没有火烧云", part("canvas", (x) => Math.min(1, x / CANVAS_SATURATION))],
          ["云层有缝隙", "满天都是云时阳光透不进来，云只是一片灰", part("gaps", (x) => (x - GAPS_FLOOR) / (1 - GAPS_FLOOR))],
          ["太阳方向没有云挡光", "太阳那一侧远处的云会把掠射的阳光挡住，云就染不上色", part("path_clear")],
          ["附近视野通透", "头顶的低云会挡住看向高处的视线", part("view")],
        ];
  return el(
    "div",
    { "aria-label": "影响指数的因素" },
    method === "skyglow" ? el("p.small.muted", "按原版公式算的成霞概率：", pct(p.prob)) : null,
    rows.map(([name, hint, x]) => {
      const level = x === null ? null : Math.round(x * 4);
      const word = level === null ? "—" : level >= 3 ? "好" : level >= 2 ? "一般" : "差";
      return el(
        "div.factor",
        { title: hint },
        el("span.small", name),
        el(
          "span.row",
          el("span.meter", { "aria-hidden": "true" }, [1, 2, 3, 4].map((i) => el("i" + (level !== null && i <= level ? ".on" : "")))),
          el("span.small", { style: { minWidth: "2.5em" } }, word),
        ),
      );
    }),
  );
}

