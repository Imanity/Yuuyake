// 说明页：这是什么、不是什么、指数怎么读、推测和实况怎么来的、数据来源与署名。
import { GRADE_HINTS, GRADE_NAMES, clear, el, gradeBadge } from "./ui.js";

export async function mount(root) {
  const a = (href, text) => el("a", { href, target: "_blank", rel: "noopener" }, text);
  clear(
    root,
    el(
      "article.prose",
      el("h1", "关于 Yuuyake"),
      el(
        "p",
        "Yuuyake（夕焼け）是给摄影爱好者的",
        el("b", "火烧云趣味推测"),
        "：粗略估计日本 91 处气象厅火山监视相机所在的地方，日出和日落时有没有机会看到被染红的云，再用这些相机拍到的画面事后检查推测准不准。",
      ),
      el(
        "div.placeholder",
        { style: { background: "var(--surface)", borderStyle: "solid" } },
        el("b", "这不是天气预报。"),
        "本站不发布天气预报，也不提供气象信息；推测可能完全不准，只适合当作拍照的参考。安排出行和户外活动请以",
        a("https://www.jma.go.jp/", "气象厅"),
        "等官方信息为准；去火山附近请留意火山情报和入山限制。",
      ),

      el("h2", "火烧云指数（0–4 级）"),
      el(
        "div.scale",
        GRADE_NAMES.map((n, g) => [gradeBadge(g), el("span", GRADE_HINTS[g])]),
      ),
      el("p.small.muted", "推测和实况用同一套 0–4 级，以日出或日落前后最好看的一刻为准。"),

      el("h2", "推测是怎么来的"),
      el(
        "ul",
        el("li", "每天 01:00 和 13:00（日本时间）更新，覆盖之后约一天半里的日出、日落。"),
        el("li", "看三件事：高处有没有中高云当「画布」、太阳那一侧远处有没有低云挡光、相机头顶有没有低云挡住视线。三者都好，指数才高。"),
        el("li", "分别用气象厅 MSM 和 ECMWF 两套数值模式的云量各算一次，取平均；两者差得多时，推测就不太可靠。"),
        el("li", "另有一个「只看云量」的对照组，用来检验上面的方法是不是真的更好。"),
        el("li", "现在是第一版经验公式（baseline-v0）。等实况攒够，会用它们校准出「标定模型」。"),
      ),

      el("h2", "实况是怎么来的"),
      el(
        "ul",
        el("li", "采集器只在日出、日落前 20 分钟到后 15 分钟抓取相机画面，原图保留 30 天。"),
        el("li", "每天 23:40，Claude（Anthropic 的 AI）看每次日出、日落里的 6 张画面，按上面的等级打分；看不清（夜间、起雾、镜头有水滴等）的不计入。"),
        el("li", "项目负责人也会人工打分，用来校对 Claude；同一个事件人工打分优先。"),
      ),

      el("h2", "三个页面"),
      el(
        "ul",
        el("li", el("a", { href: "#/guess" }, "推测"), "：最新一次推测，选日出或日落，看哪里指数高。"),
        el("li", el("a", { href: "#/review" }, "回顾"), "：选一个过去的日出或日落，看各相机拍到了什么、当时推测了多少、差了几级。"),
        el("li", el("a", { href: "#/board" }, "看板"), "：哪种推测更准、数据是否完整、打分额度用了多少。"),
      ),

      el("h2", "数据来源与署名"),
      el(
        "ul",
        el("li", a("https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php", "出典：気象庁ホームページ（監視カメラ画像）"), "，依", a("https://www.jma.go.jp/jma/kishou/info/coment.html", "公共データ利用規約（第1.0版）"), "使用。"),
        el("li", a("https://open-meteo.com/", "Weather data by Open-Meteo.com"), "（CC BY 4.0），数值模式：JMA MSM、ECMWF IFS。本站只显示由它们算出的指数，不显示原始气象数值。"),
        el("li", a("https://maps.gsi.go.jp/development/ichiran.html", "地図：国土地理院"), "（淡色地図）。"),
        el("li", "地图组件 ", a("https://leafletjs.com/", "Leaflet"), "（BSD-2-Clause）。"),
      ),

      el("h2", "其他"),
      el(
        "ul",
        el("li", "本站不使用统计脚本、广告或第三方 cookie；只有标注者登录时会保存一个登录 cookie。"),
        el("li", "代码公开在 ", a("https://github.com/Imanity/Yuuyake", "GitHub"), "。"),
      ),
    ),
  );
  return {};
}
