// test_point.py 用：在 Node 里跑网页的单点推测（web/js/point.js），接口的回答由 Python 那边录好传进来，不访问网络。
// 标准输入：{now, cases: [{lat, lon, event_date, event, now, replies: {查询: {status, body}}}]}；标准输出：每个案例的结果和它发出的请求。
import { readFileSync } from "node:fs";
import { CONFIG, guessPoint, inArea, nextEvent } from "../web/js/point.js";
import { VERSIONS } from "../web/js/glow.js";

const input = JSON.parse(readFileSync(0, "utf8"));
const keyOf = (url) => {
  const u = new URL(url);
  return `${u.hostname}?${[...u.searchParams].map(([k, v]) => `${k}=${v}`).sort().join("&")}`;
};

const cases = [];
for (const c of input.cases) {
  const asked = [];
  const fetchImpl = async (url, init) => {
    init.signal?.throwIfAborted();
    const key = keyOf(url);
    asked.push(key);
    const r = c.replies[key] ?? { status: 400, body: { error: true, reason: `unexpected request ${key}` } };
    return { status: r.status, ok: r.status < 400, json: async () => r.body };
  };
  const now = Date.parse(c.now);
  try {
    cases.push({ asked, next: nextEvent(c.lat, c.lon, now), result: await guessPoint(c, { now, fetchImpl }) });
  } catch (err) {
    cases.push({ asked, error: { kind: err.kind ?? null, message: err.message } });
  }
}
process.stdout.write(JSON.stringify({ config: CONFIG, versions: VERSIONS, area: (input.area ?? []).map(([a, b]) => inArea(a, b)), cases }));
