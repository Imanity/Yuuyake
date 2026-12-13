// 入口：hash 路由（#/guess、#/review、#/board、#/about）、顶栏登录状态、登录对话框。
import * as about from "./about.js";
import * as board from "./board.js";
import * as guess from "./guess.js";
import * as review from "./review.js";
import { api, clear, el, errorBox, hideTip, invalidate, post } from "./ui.js";

const PAGES = {
  guess: { mod: guess, title: "推测" },
  review: { mod: review, title: "回顾" },
  board: { mod: board, title: "看板" },
  about: { mod: about, title: "说明" },
};
const app = document.getElementById("app");
const who = document.getElementById("who");
const dialog = document.getElementById("login");

const auth = {
  enabled: false,
  loggedIn: false,
  open: () => openLogin(),
  loggedOut: () => {
    auth.loggedIn = false;
    renderWho();
  },
};

function parse() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [name, query = ""] = raw.split("?");
  const params = Object.fromEntries(new URLSearchParams(query));
  return { name: PAGES[name] ? name : "guess", params };
}

/** 页面内改参数：只改地址栏，不触发重新挂载。 */
function setParams(name, params, { push = false } = {}) {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString();
  const hash = `#/${name}${q ? `?${q}` : ""}`;
  if (hash === location.hash) return;
  history[push ? "pushState" : "replaceState"](null, "", hash);
  current.hash = location.hash;
}

const current = { name: null, page: null, hash: null };

async function route() {
  if (location.hash === current.hash && current.page) return;
  hideTip();
  const { name, params } = parse();
  current.hash = location.hash;
  for (const a of document.querySelectorAll(".tabs a")) {
    if (a.dataset.page === name) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  document.title = `${PAGES[name].title} · Yuuyake 火烧云推测（摄影参考）`;
  if (current.name === name && current.page?.update) {
    current.page.update(params);
    return;
  }
  current.page?.unmount?.();
  current.page = null;
  current.name = name;
  const nav = { set: (p, opts) => setParams(name, p, opts), auth };
  try {
    current.page = (await PAGES[name].mod.mount(app, params, nav)) || {};
  } catch (err) {
    console.error(err);
    clear(app, el("div", { style: { padding: "16px" } }, errorBox(err)));
  }
}

function renderWho() {
  if (!auth.enabled) return clear(who);
  if (auth.loggedIn) {
    clear(
      who,
      el("span.label", "标注者"),
      el(
        "button.btn.ghost",
        {
          type: "button",
          onclick: async () => {
            await post("/api/logout", {}).catch(() => {});
            auth.loggedIn = false;
            invalidate("/api/");
            renderWho();
            remount();
          },
        },
        "退出",
      ),
    );
  } else {
    clear(who, el("button.btn.ghost", { type: "button", onclick: openLogin, title: "人工打分需要登录" }, "登录"));
  }
}

function remount() {
  current.hash = null;
  current.page?.unmount?.();
  current.page = null;
  current.name = null;
  route();
}

function openLogin() {
  document.getElementById("login-error").textContent = "";
  dialog.showModal();
  dialog.querySelector("input[name=key]").focus();
}

document.getElementById("login-cancel").addEventListener("click", () => dialog.close());
document.getElementById("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = dialog.querySelector("input[name=key]");
  const error = document.getElementById("login-error");
  error.textContent = "";
  try {
    await post("/api/login", { key: input.value });
    input.value = "";
    dialog.close();
    auth.loggedIn = true;
    invalidate("/api/");
    renderWho();
    remount();
  } catch (err) {
    error.textContent = err.message;
  }
});

async function boot() {
  try {
    const meta = await api("/api/meta", { fresh: true });
    auth.enabled = meta.login_enabled;
    auth.loggedIn = meta.logged_in;
    const credits = document.getElementById("credits");
    const a = (href, text) => el("a", { href, target: "_blank", rel: "noopener" }, text);
    clear(
      credits,
      a("https://www.data.jma.go.jp/vois/data/obs/volcam/volcam.php", meta.attribution.jma),
      " · ",
      a("https://open-meteo.com/", meta.attribution.open_meteo),
      " · ",
      a("https://maps.gsi.go.jp/development/ichiran.html", meta.attribution.map),
      " · ",
      el("a", { href: "#/about" }, "说明"),
    );
  } catch {
    // 元信息拿不到也照常显示页面（署名的静态文字已在 HTML 里）
  }
  renderWho();
  route();
}

window.addEventListener("hashchange", route);
window.addEventListener("popstate", route);
boot();
