// 日本地图：国土地理院淡色地图 + 相机圆点。Leaflet 由 index.html 以普通脚本加载（全局 L）。
import { GRADE_NAMES, el, gradeColor } from "./ui.js";

const TILE = "https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png";
const JAPAN = [
  [26.5, 128.0],
  [45.6, 146.0],
];

export function createMap(node) {
  const map = L.map(node, {
    zoomControl: true,
    minZoom: 4,
    maxZoom: 14,
    maxBounds: [
      [18, 115],
      [52, 160],
    ],
    worldCopyJump: false,
    attributionControl: true,
  });
  map.attributionControl.setPrefix('<a href="https://leafletjs.com" target="_blank" rel="noopener">Leaflet</a>');
  L.tileLayer(TILE, {
    minZoom: 2, // 淡色地図提供 2–18 级（2026-12-13 核实 2–4 级可取）
    maxZoom: 18,
    maxNativeZoom: 18,
    attribution: '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noopener">地図：国土地理院</a>',
  }).addTo(map);
  map.fitBounds(JAPAN, { padding: [8, 8] });
  return map;
}

/**
 * 一组相机圆点。update(styleOf) 按相机重新着色：styleOf(camera) → {grade, ring, label, dim}。
 * 颜色表示等级（浅色方案，底图总是浅色）；没有数据时是空心灰圈。
 */
export function cameraLayer(map, cameras, { onSelect, tooltip }) {
  const markers = new Map();
  const layer = L.layerGroup().addTo(map);
  let selected = null;
  let lastStyle = () => ({});
  for (const cam of cameras) {
    const m = L.circleMarker([cam.lat, cam.lon], { radius: 7, weight: 2, color: "#ffffff", fillOpacity: 1, bubblingMouseEvents: false });
    m.on("click", () => onSelect(cam));
    m.bindTooltip(() => tooltip(cam), { direction: "top", offset: [0, -6], opacity: 1 });
    m.addTo(layer);
    markers.set(cam.id, m);
  }

  function paint(cam) {
    const m = markers.get(cam.id);
    const s = lastStyle(cam) || {};
    const fill = s.fill ?? gradeColor(s.grade, { forMap: true });
    const isSel = cam.id === selected;
    m.setStyle({
      radius: isSel ? 11 : s.dim ? 5 : 7,
      color: isSel ? "#191919" : fill ? "#ffffff" : "#8a8a8a",
      weight: isSel ? 3 : 2,
      fillColor: fill || "#ffffff",
      fillOpacity: fill ? 1 : 0.85,
      dashArray: s.dashed ? "2 3" : null,
    });
    if (isSel) m.bringToFront();
  }

  return {
    update(styleOf) {
      lastStyle = styleOf;
      for (const cam of cameras) paint(cam);
      // 高等级的点放到上面，免得被低等级的盖住
      [...cameras]
        .sort((a, b) => (styleOf(a)?.order ?? styleOf(a)?.grade ?? -1) - (styleOf(b)?.order ?? styleOf(b)?.grade ?? -1))
        .forEach((c) => markers.get(c.id).bringToFront());
      if (selected) markers.get(selected)?.bringToFront();
    },
    select(id, { pan = false } = {}) {
      const prev = selected;
      selected = id;
      for (const cam of cameras) if (cam.id === prev || cam.id === id) paint(cam);
      const m = markers.get(id);
      if (m && pan && !map.getBounds().pad(-0.15).contains(m.getLatLng())) map.panTo(m.getLatLng());
    },
    remove() {
      layer.remove();
    },
  };
}

/** 用户在地图上点的位置：一枚图钉，颜色是推测等级，上方常显一行文字。onPick(lat, lng) 在单击空白处时调用。 */
export function pointPin(map, onPick) {
  let pin = null;
  let timer = null;
  // 双击是放大地图：等一下，确认不是双击再算
  map.on("click", (e) => {
    clearTimeout(timer);
    timer = setTimeout(() => onPick(e.latlng.lat, e.latlng.lng), 260);
  });
  map.on("dblclick", () => clearTimeout(timer));
  map.on("unload", () => clearTimeout(timer));
  return {
    show([lat, lng], { grade = null, text }) {
      if (!pin) {
        pin = L.marker([lat, lng], { icon: L.divIcon({ className: "pin", html: el("i"), iconSize: [26, 26], iconAnchor: [13, 31] }), interactive: false, keyboard: false, zIndexOffset: 1000 }).addTo(map);
        pin.bindTooltip("", { permanent: true, direction: "top", offset: [0, -32], opacity: 1 });
      }
      pin.setLatLng([lat, lng]);
      pin.setTooltipContent(el("b", text));
      pin.getElement().style.setProperty("--pin", gradeColor(grade, { forMap: true }) || "#ffffff");
    },
    hide() {
      pin?.remove();
      pin = null;
    },
  };
}

export function mapTooltip(cam, line) {
  return el("div", el("b", cam.name), el("br"), line);
}

export function gradeLine(g, prefix = "") {
  return g === null || g === undefined ? `${prefix}暂无` : `${prefix}${g} 级 · ${GRADE_NAMES[g]}`;
}
