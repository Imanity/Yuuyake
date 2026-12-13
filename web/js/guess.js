// 推测页：地图上是最新一次推测里某个日出 / 日落的火烧云指数，右侧（窄屏在下方）是排行和单个地点的说明。
import { cameraLayer, createMap, gradeLine, mapTooltip } from "./map.js";
import {
  EVENT_LONG,
  FACING,
  api,
  clear,
  dayLabel,
  el,
  errorBox,
  eventLabel,
  gradeBadge,
  gradeLegend,
  jstDayTime,
  jstTime,
  placeholder,
} from "./ui.js";

const CANVAS_SATURATION = 0.6; // 与 forecast/baseline.py 一致
const MODEL_NAMES = { jma_msm: "气象厅 MSM", ecmwf_ifs: "ECMWF" };
const TOP_N = 12;

export async function mount(root, params, nav) {
  const mapNode = el("div.map", { role: "region", "aria-label": "推测地图" });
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
  const state = { group: null, camera: null, showAll: false };
  const layer = cameraLayer(map, cameras, {
    onSelect: (cam) => setCamera(cam.id, true),
    tooltip: (cam) => {
      const ev = current()?.byCam.get(cam.id);
      return mapTooltip(cam, ev ? `${gradeLine(ev.grade, "推测 ")} · ${jstTime(ev.event_utc)}` : "这次没有推测");
    },
  });

  const groups = (guess.groups || []).map((g) => ({ ...g, key: `${g.event_date}:${g.event}`, byCam: new Map(g.events.map((e) => [e.camera_id, e])) }));
  const current = () => groups.find((g) => g.key === state.group);

  function setCamera(id, push = false) {
    state.camera = id;
    nav.set({ g: state.group, camera: id || undefined }, { push });
    layer.select(id, { pan: true });
    render();
  }

  function apply(p) {
    const fallback = groups.find((g) => g.upcoming) || groups[groups.length - 1];
    state.group = groups.some((g) => g.key === p.g) ? p.g : fallback?.key ?? null;
    state.camera = p.camera && camById.has(p.camera) ? p.camera : null;
    const grp = current();
    layer.update((cam) => {
      const ev = grp?.byCam.get(cam.id);
      return { grade: ev?.grade ?? null, dim: !ev };
    });
    layer.select(state.camera);
    render();
  }

  function render() {
    const grp = current();
    clear(
      panel,
      header(grp),
      state.camera ? detail(grp, camById.get(state.camera)) : null,
      grp ? ranking(grp) : el("p.muted", "还没有推测。第一次推测发布后，这里会显示各地的火烧云指数。"),
      el(
        "section",
        el("h3", "之后会有"),
        placeholder("标定模型", "等实况打分攒够（约 4–6 周）后，用它校准推测，这里可以切换查看"),
        el("div", { style: { height: "6px" } }),
        placeholder("全国网格", "目前只在 91 处相机位置推测，之后再扩展到全国"),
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
              nav.set({ g: g.key, camera: state.camera || undefined }, { push: true });
              apply({ g: g.key, camera: state.camera });
            },
          },
          eventLabel(g.event_date, g.event),
          g.upcoming ? null : el("span.muted", "（已过）"),
        ),
      ),
    );
    const good = grp ? grp.events.filter((e) => (e.grade ?? 0) >= 2).length : 0;
    return el(
      "section.controls",
      el("div.head", el("div", el("h2", "火烧云推测"), el("p.small.muted", guess.issued_utc ? `${jstDayTime(guess.issued_utc)} 更新 · 下次 ${jstTime(guess.next_issue_utc)}` : "还没有发布过推测"))),
      chips,
      grp
        ? el(
            "p.small",
            `${eventLabel(grp.event_date, grp.event)}，${grp.events.length} 处里 `,
            el("b", `${good} 处`),
            ` 推测在 2 级（一般）以上。时间 ${jstTime(grp.first_utc)}–${jstTime(grp.last_utc)}（日本时间）。`,
          )
        : null,
      gradeLegend({ forMap: true }),
    );
  }

  function ranking(grp) {
    const items = state.showAll ? grp.events : grp.events.slice(0, TOP_N);
    const list = el(
      "ul.rank",
      { role: "listbox", "aria-label": "推测排行" },
      items.map((ev) => {
        const cam = camById.get(ev.camera_id);
        if (!cam) return null;
        return el(
          "li",
          { role: "option", "aria-selected": String(ev.camera_id === state.camera), tabindex: 0, onclick: () => setCamera(ev.camera_id, true), onkeydown: (e) => e.key === "Enter" && setCamera(ev.camera_id, true) },
          gradeBadge(ev.grade, { label: false }),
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

  function detail(grp, cam) {
    const ev = grp?.byCam.get(cam.id);
    const models = ev ? Object.entries(ev.models || {}) : [];
    const grades = models.map(([, m]) => m.grade).filter((g) => g !== null && g !== undefined);
    const spread = grades.length === 2 ? Math.abs(grades[0] - grades[1]) : null;
    const agree = spread === null ? null : spread === 0 ? "两个模式结论一致" : spread === 1 ? "两个模式相差 1 级" : "两个模式分歧较大，参考价值偏低";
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
            el("p.small", `${dayLabel(grp.event_date)} ${EVENT_LONG[grp.event]} ${jstTime(ev.event_utc)}`),
            el("div.row", gradeBadge(ev.grade, { big: true }), el("span.small.muted", agree)),
            el("p.small.muted", models.map(([m, v]) => `${MODEL_NAMES[m] || m} ${v.grade ?? "—"} 级`).join(" · ")),
            factors(models),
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
  return { update: apply, unmount: () => map.remove() };
}

/** 三个因素，用 4 格表示好坏，不显示云量数值。 */
function factors(models) {
  const avg = (k) => {
    const xs = models.map(([, m]) => m[k]).filter((x) => x !== null && x !== undefined);
    return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  };
  const rows = [
    ["高处有云当「画布」", "中高云被低角度的阳光从下面照亮才会变色；没有云就没有火烧云", avg("canvas") === null ? null : Math.min(1, avg("canvas") / CANVAS_SATURATION)],
    ["太阳方向没有低云挡光", "太阳那一侧远处的低云会把阳光挡住，云就染不上色", avg("path_clear")],
    ["相机附近视野通透", "头顶的低云会挡住看向高处的视线", avg("view")],
  ];
  return el(
    "div",
    { "aria-label": "影响指数的三个因素" },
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

