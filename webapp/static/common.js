"use strict";
// Общее для всех страниц: меню, запросы к серверу, уведомления.
const $ = (id) => document.getElementById(id);
const NAV = [
  ["/", "Смена"], ["/week", "Неделя"], ["/layouts", "Макеты"], ["/waiters", "Официанты"],
  ["/rotation", "Очередность"], ["/fairness", "Справедливость"], ["/journal", "Журнал"],
  ["/access", "Доступы"],
];
const OWNER_ONLY = new Set(["/journal", "/access"]);  // как в боте: журнал и доступы — только администратору
let ME = null;
let MEP = null;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function iso(d) {
  const z = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return z.toISOString().slice(0, 10);
}
function addDays(s, n) { const d = new Date(s + "T12:00:00"); d.setDate(d.getDate() + n); return iso(d); }
function ddmm(s) { return s.slice(8, 10) + "." + s.slice(5, 7); }

// роль запомнена с прошлого входа — меню сразу рисуется полностью, без «прыжков» после ответа сервера
document.body.classList.add("role-" + (localStorage.getItem("rospisRole") || "manager"));

(function renderNav() {
  const nav = $("side");
  if (!nav) return;
  nav.innerHTML = "";
  const brand = el("div", "brand");
  brand.appendChild(el("span", "mark", "Р"));
  brand.appendChild(el("span", null, "Роспись"));
  nav.appendChild(brand);
  const here = location.pathname.replace(/\/$/, "") || "/";
  NAV.forEach(([href, title]) => {
    const a = el("a", (href === here || (href !== "/" && here.startsWith(href))) ? "active" : "", title);
    a.href = href;
    if (OWNER_ONLY.has(href)) a.classList.add("owner-nav");
    nav.appendChild(a);
  });
  const who = el("div", "who");
  who.appendChild(el("span", null, "…")).id = "me";
  who.appendChild(el("br"));
  const out = el("a", null, "Выйти");
  out.href = "/logout";
  who.appendChild(out);
  nav.appendChild(who);
})();

const ICONS = {
  left: '<path d="m15 18-6-6 6-6"/>', right: '<path d="m9 18 6-6-6-6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>',
};
function icon(name) {
  return '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">' + (ICONS[name] || "") + "</svg>";
}
document.querySelectorAll("[data-icon]").forEach((b) => { b.innerHTML = icon(b.dataset.icon); });

function showLogin() {
  const m = document.querySelector("main");
  m.innerHTML = "";
  const c = el("div", "card login");
  c.appendChild(el("h1", null, "Вход"));
  c.appendChild(el("p", null, "Напишите боту /sait — он пришлёт ссылку для входа. Ссылка одноразовая, вход сохранится на 30 дней."));
  m.appendChild(c);
}

// тонкая полоска сверху, если ответ сервера дольше 150 мс — видно, что идёт загрузка
let _pending = 0, _barT = null;
const _bar = document.createElement("div");
_bar.className = "loadbar";
document.body.appendChild(_bar);
function _busy(on) {
  _pending += on ? 1 : -1;
  clearTimeout(_barT);
  if (_pending > 0) _barT = setTimeout(() => _bar.classList.add("on"), 150);
  else _bar.classList.remove("on");
}

// разделы меню загружаются заранее, пока мышь над ссылкой (Chrome/Edge/Яндекс)
(function prefetchNav() {
  if (!HTMLScriptElement.supports || !HTMLScriptElement.supports("speculationrules")) return;
  const s = document.createElement("script");
  s.type = "speculationrules";
  s.textContent = JSON.stringify({ prefetch: [{ source: "document", where: { selector_matches: ".side a" }, eagerness: "moderate" }] });
  document.head.appendChild(s);
})();

async function api(path, body) {
  _busy(true);
  try { return await _api(path, body); } finally { _busy(false); }
}
async function _api(path, body) {
  const headers = { "X-Rospis-Who": encodeURIComponent(localStorage.getItem("rospisWho") || "") };
  if (body) { headers["Content-Type"] = "application/json"; headers["X-Rospis"] = "1"; }
  const opt = body ? { method: "POST", headers, body: JSON.stringify(body) } : { headers };
  const r = await fetch(path, opt);
  let data = null;
  try { data = await r.json(); } catch (e) { data = { error: "Ошибка сервера (" + r.status + ")" }; }
  if (r.status === 401) { showLogin(); throw new Error("login"); }
  if (!r.ok) throw new Error(data.error || ("Ошибка " + r.status));
  return data;
}

function toast(text, bad) {
  let t = $("toast");
  if (!t) return;
  if (!text) { t.classList.add("hidden"); return; }
  t.textContent = text;
  t.classList.toggle("bad", !!bad);
  t.classList.remove("hidden");
  if (!bad) { clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 8000); }
}

function loadMe() {
  if (!MEP) MEP = _loadMe();
  return MEP;
}
async function _loadMe() {
  ME = await api("/api/me");
  const m = $("me");
  if (m) m.textContent = ME.shared ? "Рабочий компьютер" : ME.name + " · " + ME.role_title;
  ["owner", "manager", "viewer"].forEach((r) => document.body.classList.toggle("role-" + r, r === ME.role));
  localStorage.setItem("rospisRole", ME.role);
  if (ME.shared) sharedPicker();
  return ME;
}

function sharedPicker() {
  // общий компьютер: кто сейчас работает — чтобы в журнале было видно, кто что менял
  const who = document.querySelector(".side .who");
  if (!who || $("whosel")) return;
  const lab = el("label", "whopick");
  lab.appendChild(el("span", null, "Кто за компьютером"));
  const s = el("select", "select");
  s.id = "whosel";
  s.appendChild(el("option", null, "— выберите себя —")).value = "";
  ME.shared_names.forEach((n) => { const o = el("option", null, n); o.value = n; s.appendChild(o); });
  s.value = localStorage.getItem("rospisWho") || "";
  s.onchange = () => { localStorage.setItem("rospisWho", s.value); lab.classList.toggle("need", !s.value); };
  lab.classList.toggle("need", !s.value);
  lab.appendChild(s);
  who.insertBefore(lab, who.firstChild);
}

function canEdit() { return ME && ME.role !== "viewer"; }
