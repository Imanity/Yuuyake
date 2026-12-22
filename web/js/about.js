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
        el("li", "每天 01:00 和 13:00（日本时间）更新，覆盖之后一天里的日出、日落。"),
        el("li", "同一份数值模式数据（ECMWF），用三种方法各算一次，所以每个地方有三个推测，页面上可以切换、并排比较。"),
        el("li", "三种方法的原始指数刻度各不相同，页面上都换算成同一套 0–4 级；排行按所选方法自己的指数排。"),
        el("li", "2026 年 12 月 22 日以前还同时用气象厅 MSM 算；用头十天的实况比较后，只保留更准的 ECMWF。回顾和看板里的旧事件也都按 ECMWF 的结果显示。"),
        el("li", "另有一个「只看云量」的对照组，用来检验这些方法是不是真的比瞎猜好。等实况攒够，会用它们校准出「标定模型」。"),
      ),
      el("h3", "点地图推测别的地方"),
      el(
        "p",
        "在推测页点地图上的任意位置（限日本一带），会用同样的数据来源和同样的三种方法，当场推测那里接下来的日出或日落。",
        "数据由你的浏览器直接向 Open-Meteo 取，计算也在你的设备上完成，位置不会发给本站服务器。",
        "Open-Meteo 会看到你的 IP 地址和所选的位置（精确到约 1 公里），并按 IP 限制每天的免费用量，正常点选用不完。",
        "这些位置没有相机，事后没法检查推测得准不准。",
      ),
      el("h3", "本站基线"),
      el(
        "p",
        "本站自己的经验公式：近处有没有中高云当「画布」、云层有没有缝隙让阳光照进来、太阳那一侧远处有没有云挡住掠射的阳光、头顶有没有低云挡视线，几项都好指数才高。",
        "现在是第二版（baseline-v1）：第一版只把远处的低云算作挡光，把 12 月 13 日那种满天中高云的阴天误判成了好天；第二版把满天阴云和远处的中高云也算进去。",
      ),
      el("h3", "Skyglow 式（对照组）"),
      el(
        "p",
        "按开源项目 ",
        a("https://github.com/couletian/Skyglow", "Skyglow"),
        " 公开的方法在本站重写：低、中、高三层云各算「画布」和照到云底的阳光，再看太阳方向几百公里内的低云和空气通透度，用原作者在上海的人工定级记录上拟合的公式合成指数，按原作者的阈值分档。",
      ),
      el("h3", "sunsetglow 式（对照组）"),
      el(
        "p",
        "按开源项目 ",
        a("https://github.com/b-z/sunsetglow", "sunsetglow"),
        " 公开的方法在本站重写：沿太阳方向切一张上千公里的大气截面，逐条追踪阳光穿过空气和云的路径，算出被照亮的云在天空里占多大一片、有多红、能亮多久，按原作者的分档切成等级。",
      ),
      el(
        "p.small.muted",
        "两个对照组都是本站按公开说明独立重写的，没有拷贝原项目的代码；输入换成了本站同一次发布用的 ECMWF 数据，细节和原版有出入（例如不考虑地形），结果不代表原项目本身的水平。原项目的作者与本站无关。",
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
        el("li", el("a", { href: "#/guess" }, "推测"), "：最新一次推测，选日出或日落，看哪里指数高；点地图可以推测任意位置。"),
        el("li", el("a", { href: "#/review" }, "回顾"), "：选一个过去的日出或日落，看各相机拍到了什么、当时推测了多少、差了几级。"),
        el("li", el("a", { href: "#/board" }, "看板"), "：哪种推测更准、数据是否完整、打分额度用了多少。"),
      ),

      el("h2", "数据来源与署名"),
      el(
        "ul",
        el("li", a("https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php", "出典：気象庁ホームページ（監視カメラ画像）"), "，依", a("https://www.jma.go.jp/jma/kishou/info/coment.html", "公共データ利用規約（第1.0版）"), "使用。"),
        el("li", a("https://open-meteo.com/", "Weather data by Open-Meteo.com"), "（CC BY 4.0），数值模式：ECMWF IFS（含 0.25° 开放数据），气溶胶：CAMS。本站只显示由它们算出的指数，不显示原始气象数值。"),
        el("li", "对照组的方法来自 ", a("https://github.com/couletian/Skyglow", "couletian/Skyglow"), " 和 ", a("https://github.com/b-z/sunsetglow", "b-z/sunsetglow"), "（本站独立重写）。"),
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
