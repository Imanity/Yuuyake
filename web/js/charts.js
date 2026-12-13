// 小型 SVG 图表：竖条（按日期）和横条（按方法）。单一系列不加图例；悬停显示数值；坐标轴和网格线弱化。
import { el, hideTip, hoverTip, svg } from "./ui.js";

const W = 640;

function niceMax(v) {
  if (!(v > 0)) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (v <= m * p) return m * p;
  return 10 * p;
}

/** 只有顶端是圆角的柱子，贴着基线。 */
function barPath(x, y, w, h, r = 4) {
  if (h <= 0) return "";
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

/**
 * 竖条图。rows: [{label, value, tip, muted}]；value 可为 null（画空位）。
 * opts: {height, yFormat, max, refLine: {value, label}}
 */
export function columns(rows, { height = 180, yFormat = (v) => `${v}`, max, refLine, ariaLabel } = {}) {
  const padL = 40,
    padR = 8,
    padT = 10,
    padB = 26;
  const plotW = W - padL - padR;
  const plotH = height - padT - padB;
  const top = max ?? niceMax(Math.max(0, ...rows.map((r) => r.value ?? 0), refLine?.value ?? 0));
  const y = (v) => padT + plotH - (v / top) * plotH;
  const n = Math.max(rows.length, 1);
  const slot = plotW / n;
  const bw = Math.max(3, Math.min(28, slot - 2));
  const g = svg("svg", { viewBox: `0 0 ${W} ${height}`, role: "img", "aria-label": ariaLabel || "柱状图" });
  for (const t of [0, 0.5, 1]) {
    const v = top * t;
    g.append(svg("line", { class: t === 0 ? "axis" : "grid", x1: padL, x2: W - padR, y1: y(v), y2: y(v) }));
    g.append(svg("text", { x: padL - 6, y: y(v) + 4, "text-anchor": "end" }, yFormat(v)));
  }
  if (refLine) {
    g.append(svg("line", { x1: padL, x2: W - padR, y1: y(refLine.value), y2: y(refLine.value), stroke: "currentColor", "stroke-dasharray": "4 3", opacity: 0.5 }));
    g.append(svg("text", { x: W - padR, y: y(refLine.value) - 4, "text-anchor": "end" }, refLine.label));
  }
  const every = Math.ceil(n / 8);
  rows.forEach((r, i) => {
    const x = padL + i * slot + (slot - bw) / 2;
    if (r.value !== null && r.value !== undefined && r.value > 0) {
      const h = y(0) - y(Math.min(r.value, top));
      const bar = svg("path", { class: "bar", d: barPath(x, y(0) - h, bw, h), opacity: r.muted ? 0.45 : 1 });
      g.append(bar);
    }
    // 命中区域比柱子大，便于悬停和点按
    const hit = svg("rect", { x: padL + i * slot, y: padT, width: slot, height: plotH, fill: "transparent" });
    if (r.tip) hoverTip(hit, r.tip);
    g.append(hit);
    if (i % every === 0 || i === n - 1) g.append(svg("text", { x: x + bw / 2, y: height - 8, "text-anchor": "middle" }, r.label));
  });
  g.addEventListener("pointerleave", hideTip);
  return el("div.chart", g);
}

/** 横条：rows [{label, value, text, tip, muted}]，value 已归一到 0–1。 */
export function hbars(rows) {
  return el(
    "div",
    rows.map((r) => {
      const node = el(
        "div.hbar",
        el("span", { title: r.label }, r.label),
        el("span.track", r.value === null || r.value === undefined ? null : el("i", { style: { width: `${Math.max(1, r.value * 100)}%`, opacity: r.muted ? 0.45 : 1 } })),
        el("span.num.tnum", { style: { textAlign: "right" } }, r.text ?? "—"),
      );
      if (r.tip) hoverTip(node, r.tip);
      return node;
    }),
  );
}
