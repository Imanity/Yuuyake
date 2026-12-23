// 看板：准确度、每日 Claude 额度、数据健康、Claude 与人工的一致度、相机质量、方法版本。
import { columns } from "./charts.js";
import {
  FACING,
  ISSUE_NAMES,
  LEAD_NAMES,
  VIEW_NAMES,
  api,
  clear,
  comboTable,
  dayLabel,
  el,
  errorBox,
  excludeReason,
  hoverTip,
  invalidate,
  jstDayTime,
  pct,
  placeholder,
  post,
  seg,
} from "./ui.js";

export async function mount(root, params, nav) {
  const wrap = el("div.board", el("p.loading", "加载中…"));
  clear(root, wrap);
  let board, cameras;
  try {
    [board, { cameras }] = await Promise.all([api("/api/board"), api("/api/cameras")]);
  } catch (err) {
    clear(wrap, errorBox(err));
    return {};
  }
  const camById = new Map(cameras.map((c) => [c.id, c]));
  const state = { lead: params.lead === "same-day" ? "same-day" : "day-ahead", sort: "labeled", dir: -1, filter: "" };

  function render() {
    clear(wrap, accuracyCard(), quotaCard(), healthCard(), agreementCard(), methodsCard(), camerasCard());
  }

  // ---- 准确度 -------------------------------------------------------------------

  function accuracyCard() {
    const acc = board.accuracy[state.lead];
    const meta = board.method_meta;
    const byKey = new Map(acc.methods.map((m) => [m.key, m]));
    const scored = acc.methods.filter((m) => !m.placeholder && m.mae !== undefined);
    const worst = Math.max(2, ...scored.map((m) => m.mae));
    const best = scored.length ? scored.reduce((a, b) => (b.mae < a.mae ? b : a)) : null;
    const tip = (m) =>
      el(
        "div",
        el("b", m.name),
        el("br"),
        m.mae === undefined
          ? "还没有可比较的事件"
          : [`平均差 ${m.mae.toFixed(2)} 级 · ${m.n} 个事件`, el("br"), `整体${m.bias > 0 ? "偏高" : m.bias < 0 ? "偏低" : "不偏"} ${Math.abs(m.bias).toFixed(2)} 级`],
      );
    const cell = (key) => {
      const m = byKey.get(key);
      if (!m || m.mae === undefined) return el("span.muted", "—");
      const node = el(
        "span.row",
        { style: { gap: "6px", flexWrap: "nowrap" } },
        el("span.inbar.track", { "aria-hidden": "true" }, el("i", { style: { width: `${Math.round((m.mae / worst) * 100)}%`, opacity: acc.enough ? 1 : 0.5 } })),
        best && m.key === best.key ? el("b", m.mae.toFixed(2)) : m.mae.toFixed(2),
      );
      return hoverTip(node, () => tip(m));
    };
    const naive = byKey.get(meta.naive.key);
    return el(
      "section.card.wide",
      el(
        "div.head",
        el("h2", "哪种推测更准"),
        seg(
          Object.entries(LEAD_NAMES),
          state.lead,
          (l) => {
            state.lead = l;
            nav.set({ lead: l === "day-ahead" ? undefined : l });
            render();
          },
          "提前量",
        ),
      ),
      acc.enough
        ? el("p.lead", best ? ["目前最准的是 ", el("b", best.name), `：和实况平均差 ${best.mae.toFixed(2)} 级（${acc.n} 个事件）。`] : "")
        : el(
            "p.lead",
            el("b", "样本还不够。"),
            `现在有 ${acc.n} 个事件同时有推测和实况，至少要 ${board.min_samples} 个才好比较；下面的数字只是先看看。`,
          ),
      el("p.small.muted", "每格是推测等级和实况等级平均相差多少级（0–4 级制），越小越好，条越短越好；粗体是目前最好的。"),
      comboTable(meta, cell, { label: "各推测与实况的平均差", column: "平均差（级）" }),
      el(
        "p.small.muted",
        "对照组「只看云量」：",
        naive && naive.mae !== undefined ? `${naive.mae.toFixed(2)} 级（${naive.n} 个事件）` : "—",
        " · 标定模型：待上线（实况攒够后用它校准）。",
      ),
      el(
        "details",
        el("summary", "更多指标"),
        el(
          "div.tablewrap",
          el(
            "table",
            el(
              "thead",
              el(
                "tr",
                el("th", "方法"),
                el("th.num", "事件"),
                el("th.num", { title: "推测等级 − 实况等级的平均值；正数表示总体偏高" }, "偏差"),
                el("th.num", { title: "实况 ≥2 级的事件里，推测也 ≥2 级的比例" }, "好天抓到"),
                el("th.num", { title: "推测 ≥2 级的事件里，实况却 <2 级的比例" }, "空报"),
                el("th.num", { title: "用指数区分「≥2 级」和「<2 级」的能力，0.5 等于瞎猜，1 为完美" }, "AUC"),
                el("th.num", { title: "指数和实况等级的排序相关，越接近 1 越好" }, "排序相关"),
              ),
            ),
            el(
              "tbody",
              acc.methods.map((m) =>
                el(
                  "tr" + (m.placeholder ? ".dim" : ""),
                  el("td", m.name),
                  el("td.num", m.placeholder ? "—" : m.n),
                  el("td.num", fmt(m.bias, 2, true)),
                  el("td.num", pct(m.hit_rate)),
                  el("td.num", pct(m.false_alarm)),
                  el("td.num", fmt(m.auc, 2)),
                  el("td.num", fmt(m.spearman, 2)),
                ),
              ),
            ),
          ),
        ),
        el(
          "p.small.muted",
          "三种方法：本站基线、按 Skyglow 和 sunsetglow 两个开源项目的方法在本站重写的对照组，都用 ECMWF 的数据计算。三种方法的指数刻度不同，偏差和平均差按换算后的 0–4 级算，AUC 和排序相关只看各自指数的排序。实况以人工打分优先，其次是 Claude 打分；看不清的事件和关掉的相机不计入。",
        ),
      ),
    );
  }

  // ---- Claude 额度 ----------------------------------------------------------------

  function quotaCard() {
    const q = board.quota;
    const run = q.latest_run;
    const u = run?.utilization_last || {};
    const days = fillDays(q.days, 30, (d) => d.date);
    return el(
      "section.card",
      el("h2", "每日 Claude 打分额度"),
      run
        ? [
            el("p.lead", `最近一次 ${jstDayTime(run.started_utc)}：打分 `, el("b", `${run.labeled} 个事件`), run.failed ? `，失败 ${run.failed} 个` : "", "。"),
            el(
              "div.row",
              usage("5 小时窗口", u.five_hour, q.max_utilization),
              usage("7 天窗口", u.seven_day, q.max_utilization),
            ),
            run.stopped ? el("p.small", el("span.status.warning", "提前停止"), " ", run.stopped) : null,
          ]
        : q.days.length
          ? el(
              "p.lead",
              `最近一天 ${dayLabel(q.days[q.days.length - 1].date)}：打分 `,
              el("b", `${q.days[q.days.length - 1].events} 个事件`),
              el("span.small.muted", "（订阅占用从下一次打分起记录）"),
            )
          : el("p.lead.muted", "还没有打分记录。"),
      columns(
        days.map(({ day, row }) => ({
          label: dayLabel(day, { week: false }),
          value: row?.events ?? 0,
          tip: () =>
            el(
              "div",
              el("b", dayLabel(day)),
              el("br"),
              row
                ? [
                    `打分 ${row.events} 个事件`,
                    el("br"),
                    `输入 ${kTok(row.tokens_in)} · 输出 ${kTok(row.tokens_out)} token`,
                    el("br"),
                    `按 API 价格折算 $${row.cost_usd_equiv.toFixed(3)}`,
                    row.seven_day_delta !== null && row.seven_day_delta !== undefined ? [el("br"), `7 天窗口用掉 ${pct(row.seven_day_delta)}`] : null,
                  ]
                : "没有打分",
            ),
        })),
        { ariaLabel: "每天打分的事件数", height: 150 },
      ),
      el("p.small.muted", `每天 23:40（日本时间）用 ${q.model} 给当天的画面打分，走项目负责人的 Claude 订阅；任一窗口占用超过 ${pct(q.max_utilization)} 就自动停下，第二天接着打。`),
    );
  }

  function usage(name, x, limit) {
    const cls = x === null || x === undefined ? "" : x >= limit ? ".critical" : x >= limit * 0.75 ? ".warning" : ".good";
    return el("div", { style: { minWidth: "130px" } }, el("div.small.muted", name), el("div.hero.tnum", pct(x)), el("span.status.small" + cls, x === null || x === undefined ? "未知" : x >= limit ? "已到上限" : x >= limit * 0.75 ? "接近上限" : "充足"));
  }

  // ---- 数据健康 -------------------------------------------------------------------

  function healthCard() {
    const h = board.health;
    const c = h.collector;
    const days = h.days;
    const last7 = [...days].reverse().slice(0, 7);
    const status = !c
      ? el("span.status", "采集器状态未知")
      : c.ok
        ? el("span.status.good", "采集正常")
        : el("span.status.critical", `采集有问题：${(c.problems || []).join("；") || "原因未知"}`);
    return el(
      "section.card",
      el("h2", "数据健康"),
      el("p.lead", status, c?.heartbeat_utc ? el("span.small.muted", ` · 心跳 ${jstDayTime(c.heartbeat_utc)}`) : null),
      days.length
        ? columns(
            days.map((d) => ({
              label: dayLabel(d.date, { week: false }),
              value: d.frames_expected ? Math.min(1.2, d.frames / d.frames_expected) : null,
              tip: () => el("div", el("b", dayLabel(d.date)), el("br"), `画面 ${d.frames} / 应有 ${d.frames_expected} 张`, el("br"), `可打分 ${d.events_eligible} · 已打分 ${d.events_labeled} · 人工 ${d.events_human}`),
            })),
            { ariaLabel: "每天采集完整度", height: 140, max: 1.2, yFormat: (v) => `${Math.round(v * 100)}%`, refLine: { value: 1, label: "100%" } },
          )
        : el("p.muted", "还没有采集记录。"),
      last7.length
        ? el(
            "div.tablewrap",
            el(
              "table",
              el("thead", el("tr", el("th", "日期"), el("th.num", "画面"), el("th.num", { title: "去掉冻结帧后至少有 3 张的事件" }, "可打分"), el("th.num", "Claude"), el("th.num", "人工"), el("th.num", "推测"))),
              el(
                "tbody",
                last7.map((d) =>
                  el(
                    "tr",
                    el("td", el("a", { href: `#/review?date=${d.date}` }, dayLabel(d.date))),
                    el("td.num", `${d.frames}/${d.frames_expected}`),
                    el("td.num", d.events_eligible),
                    el("td.num", d.events_labeled),
                    el("td.num", d.events_human),
                    el("td.num", d.events_guessed),
                  ),
                ),
              ),
            ),
          )
        : null,
      h.purge
        ? el("p.small", `最早的原图是 ${dayLabel(h.purge.oldest_date)}，将在 ${dayLabel(h.purge.delete_on)} 删除（还剩 ${h.purge.days_left} 天）。打分、推测和索引一直保留。`)
        : null,
      h.issues.length
        ? el(
            "details",
            el("summary", "最近的推测发布"),
            el("ul.small", h.issues.slice().reverse().map((x) => el("li", `${jstDayTime(x.issued_utc)} · ${x.events} 个事件 · ${x.calls} 次调用${x.kind === "backfill" ? " · 补发" : ""}`))),
          )
        : null,
    );
  }

  // ---- 一致度 ---------------------------------------------------------------------

  function agreementCard() {
    const a = board.agreement;
    if (!a.pairs)
      return el(
        "section.card",
        el("h2", "Claude 和人工打分一致吗"),
        placeholder("等人工打分", "在回顾页登录后给一些事件打分，这里会显示 Claude 和人的一致程度，用来判断 Claude 的打分能不能当实况。"),
      );
    const max = Math.max(1, ...a.matrix.flat());
    return el(
      "section.card",
      el("h2", "Claude 和人工打分一致吗"),
      el("div.row", { style: { gap: "28px", marginBottom: "10px" } }, el("div", el("div.hero", pct(a.exact)), el("div.small.muted", "完全一致")), el("div", el("div.hero", pct(a.within1)), el("div.small.muted", "相差不超过 1 级")), el("div", el("div.hero", a.pairs), el("div.small.muted", "个事件"))),
      el(
        "div.matrix",
        { role: "table", "aria-label": "人工（行）与 Claude（列）的打分对照" },
        el("div.h", "人工＼Claude"),
        [0, 1, 2, 3, 4].map((g) => el("div.h", `${g}`)),
        a.matrix.map((row, h) => [
          el("div.h", `${h}`),
          row.map((n, c) => {
            const cell = el("div", { style: { background: n ? `color-mix(in srgb, var(--bar) ${Math.round(15 + (n / max) * 70)}%, transparent)` : "var(--surface-2)", color: n / max > 0.6 ? "#fff" : "var(--text)", fontWeight: h === c ? 700 : 400 } }, n || "");
            return hoverTip(cell, `人工 ${h} 级、Claude ${c} 级：${n} 个事件`);
          }),
        ]),
      ),
      a.disagreements.length
        ? el(
            "details",
            el("summary", `相差 2 级以上的 ${a.disagreements.length} 个事件`),
            el("ul.small", a.disagreements.map((d) => el("li", el("a", { href: `#/review?date=${d.date}&event=${d.event}&camera=${encodeURIComponent(d.camera_id)}` }, `${dayLabel(d.date)} ${camById.get(d.camera_id)?.name || d.camera_id}`), ` · 人工 ${d.human} / Claude ${d.claude}`))),
          )
        : null,
    );
  }

  // ---- 相机 -----------------------------------------------------------------------

  function camerasCard() {
    const cols = [
      ["name", "相机", (c) => c.name],
      ["facing", "朝向", (c) => c.facing || ""],
      ["sky", "天空", (c) => c.profile?.sky_pct ?? -1],
      ["view", "视野", (c) => c.profile?.view || ""],
      ["labeled", "打分次数", (c) => c.labeled],
      ["usable_rate", "能看清", (c) => c.usable_rate ?? -1],
      ["frozen_rate", "画面不更新", (c) => c.frozen_rate ?? -1],
      ["mae", "平均差", (c) => c.mae ?? 99],
      ["include", "参与统计", (c) => (c.include ? 1 : 0)],
    ];
    const key = cols.find((c) => c[0] === state.sort)[2];
    const q = state.filter.trim().toLowerCase();
    const rows = board.cameras
      .filter((c) => !q || `${c.name} ${c.volcano} ${c.code}`.toLowerCase().includes(q))
      .sort((a, b) => {
        const x = key(a),
          y = key(b);
        return (typeof x === "string" ? x.localeCompare(y, "ja") : x - y) * state.dir;
      });
    const search = el("input", { type: "search", placeholder: "搜索相机或火山", value: state.filter, "aria-label": "搜索相机", style: { maxWidth: "220px" } });
    search.addEventListener("input", () => {
      state.filter = search.value;
      const pos = search.selectionStart;
      render();
      const again = wrap.querySelector('input[type="search"]');
      again.focus();
      again.setSelectionRange(pos, pos);
    });
    return el(
      "section.card.wide",
      el("div.head", el("h2", `相机（${board.cameras.length} 台）`), search),
      el(
        "p.small.muted",
        "「天空」「视野」来自相机档案（Claude 看几张白天的画面判断一次）：天空不到两成、对着火口的长焦或画质太差的相机，默认不计入准确度。「能看清」是 Claude 认为当次画面可以判断的比例；「画面不更新」是连续相同帧的比例。登录后可以手动打开或关掉，手动设置优先于档案。",
      ),
      el(
        "div.tablewrap",
        el(
          "table",
          el(
            "thead",
            el(
              "tr",
              cols.map(([k, name]) =>
                el(
                  "th.sortable" + (["sky", "labeled", "usable_rate", "frozen_rate", "mae"].includes(k) ? ".num" : ""),
                  {
                    "aria-sort": state.sort === k ? (state.dir > 0 ? "ascending" : "descending") : null,
                    tabindex: 0,
                    onclick: () => {
                      state.dir = state.sort === k ? -state.dir : k === "name" || k === "mae" ? 1 : -1;
                      state.sort = k;
                      render();
                    },
                  },
                  name,
                  state.sort === k ? (state.dir > 0 ? " ▲" : " ▼") : "",
                ),
              ),
              el("th", "常见问题"),
            ),
          ),
          el(
            "tbody",
            rows.map((c) =>
              el(
                "tr" + (c.include ? "" : ".dim"),
                el("td", el("a", { href: `#/review?camera=${encodeURIComponent(c.id)}` }, c.name)),
                el("td", FACING[c.facing] || "—", c.facing && c.facing_confidence !== "confirmed" ? el("span.muted", "？") : null),
                el("td.num", c.profile?.sky_pct == null ? "—" : `${c.profile.sky_pct}%`),
                el("td", c.profile?.unsure ? el("span.muted", "没看清") : c.profile ? VIEW_NAMES[c.profile.view] || c.profile.view : "—"),
                el("td.num", c.labeled),
                el("td.num", rate(c.usable_rate)),
                el("td.num", rate(c.frozen_rate)),
                el("td.num", c.mae === null ? "—" : c.mae.toFixed(1)),
                el("td", nav.auth.loggedIn ? includeToggle(c) : c.include ? "是" : "否", excludeReason(c) ? el("span.small.muted", ` ${excludeReason(c)}`) : null),
                el("td", c.top_issues.map((i) => el("span.tag", ISSUE_NAMES[i] || i))),
              ),
            ),
          ),
        ),
      ),
    );
  }

  function includeToggle(c) {
    const box = el("input", { type: "checkbox", checked: c.include, "aria-label": `${c.name} 参与统计` });
    box.addEventListener("change", async () => {
      try {
        await post("/api/camera-flag", { camera: c.id, include: box.checked, note: "" });
        c.include = box.checked;
        c.include_manual = true;
        invalidate("/api/");
      } catch (err) {
        box.checked = !box.checked;
        if (err.status === 401) nav.auth.loggedOut();
        alert(err.message);
      }
    });
    return box;
  }

  // ---- 方法 -----------------------------------------------------------------------

  function methodsCard() {
    return el(
      "section.card",
      el("h2", "推测方法"),
      board.methods.length
        ? el(
            "table",
            el("thead", el("tr", el("th", "方法"), el("th", "版本"), el("th", "使用时间"), el("th.num", "发布次数"))),
            el("tbody", board.methods.map((m) => el("tr", el("td", m.name), el("td.small", m.method), el("td", `${jstDayTime(m.first_utc)} 起`), el("td.num", m.issues)))),
          )
        : el("p.muted", "还没有发布过推测。"),
      el(
        "p.small.muted",
        "本站基线 2026 年 12 月 23 日起用 baseline-v2，旧的推测也按它重算过。它的参数是按 12 月 12 日到 22 日的画面定的，这段时间的成绩会偏好，之后的才算真正的检验。Skyglow 式、sunsetglow 式是按两个开源项目的方法在本站重写的对照组，说明见",
        el("a", { href: "#/about" }, "说明页"),
        "。重算过的旧发布按重算后的版本计。",
      ),
      el("div", { style: { display: "grid", gap: "6px", marginTop: "8px" } }, placeholder("标定模型", "用实况打分校准基线，数据攒够后训练"), placeholder("历史回算", "新方法上线前，先在过去的事件上回算比较"), placeholder("全国网格", "之后从 91 处相机扩展到全国")),
      el("p.small.muted", `看板数据生成于 ${jstDayTime(board.generated_utc)}，每分钟最多刷新一次。`),
    );
  }

  render();
  return {
    update: (p) => {
      const lead = p.lead === "same-day" ? "same-day" : "day-ahead";
      if (lead !== state.lead) {
        state.lead = lead;
        render();
      }
    },
  };
}

function fillDays(rows, n, dayOf) {
  const byDay = new Map(rows.map((r) => [dayOf(r), r]));
  const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Tokyo" });
  const first = rows.length ? dayOf(rows[0]) : today;
  const out = [];
  for (let t = Date.parse(today); out.length < n; t -= 86400000) {
    const day = new Date(t).toISOString().slice(0, 10);
    out.unshift({ day, row: byDay.get(day) });
    if (day <= first && out.length >= 7) break;
  }
  return out;
}

const fmt = (x, d, signed = false) => (x === null || x === undefined ? "—" : `${signed && x > 0 ? "+" : ""}${x.toFixed(d)}`);
const kTok = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(0)}k` : `${n}`);

function rate(x) {
  if (x === null || x === undefined) return "—";
  return el("span.row", { style: { gap: "6px", justifyContent: "flex-end", flexWrap: "nowrap" } }, el("span.inbar.track", el("i", { style: { width: `${Math.round(x * 100)}%` } })), pct(x));
}

