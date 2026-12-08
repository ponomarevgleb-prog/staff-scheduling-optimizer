"use strict";
// Экран «Смена»: роспись дня, перетаскивание фамилий по позициям, команды, утверждение.
let S = null;          // состояние дня с сервера
let slotT = null;      // выбранная роспись (час)
let picked = null;     // выбранный нажатием человек {wid}
let busy = false;
const lastWhere = {};  // {час: {wid: позиция}} — чтобы подсветить тех, кто только что переместился

function dayFromUrl() { return new URLSearchParams(location.search).get("d") || iso(new Date()); }

async function load(day) {
  try {
    S = await api("/api/day?d=" + day);
  } catch (e) {
    if (e.message === "login") return;
    $("screen").classList.remove("hidden");
    S = null;
    $("title").textContent = day;
    $("date").value = day;
    $("status").textContent = "";
    $("tabs").innerHTML = "";
    toast(e.message, true);
    return;
  }
  history.replaceState(null, "", "?d=" + S.day);
  if (!S.slots.some((s) => s.t === slotT)) slotT = (S.slots.find((s) => s.main) || S.slots[0]).t;
  picked = null;
  toast("");
  render();
}

async function act(action, extra) {
  if (busy || !S) return;
  busy = true;
  document.body.style.cursor = "progress";
  try {
    S = await api("/api/" + action, Object.assign({ d: S.day }, extra || {}));
    if (!S.slots.some((s) => s.t === slotT)) slotT = (S.slots.find((s) => s.main) || S.slots[0]).t;
    picked = null;
    render();
    toast(S.message || "");
    return true;
  } catch (e) {
    if (e.message !== "login") toast(e.message, true);
    return false;
  } finally {
    busy = false;
    document.body.style.cursor = "";
  }
}

function person(wid) { return S.people[String(wid)] || { name: "?", hours: "" }; }

function render() {
  $("login").classList.add("hidden");
  $("screen").classList.remove("hidden");
  $("title").textContent = S.title;
  $("date").value = S.day;
  $("status").textContent = S.approved ? S.info.charAt(0).toUpperCase() + S.info.slice(1) : (S.dirty ? "Есть неутверждённые правки" : "Черновик бота — ещё не утверждён");
  const ap = $("approve");
  ap.textContent = S.approved ? "Утверждено" : (S.dirty && S.info !== "черновик бота" ? "Утвердить заново" : "Утвердить");
  ap.className = "btn " + (S.approved ? "done" : "main");
  ap.disabled = S.approved;
  $("undo").disabled = !S.dirty;
  $("download").href = "/api/image?d=" + S.day + "&t=all";
  $("pdf").href = "/api/day.pdf?d=" + S.day;

  const tabs = $("tabs");
  tabs.innerHTML = "";
  S.slots.forEach((s) => {
    const b = el("button", "tab" + (s.t === slotT ? " sel" : "") + (s.main ? " main" : ""));
    b.type = "button";
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", s.t === slotT ? "true" : "false");
    b.style.flex = (s.until - s.t) + " 1 0";
    b.appendChild(el("span", null, s.t + ":00 – " + s.until + ":00"));
    b.appendChild(el("small", null, s.size + " чел. · " + s.kind.toLowerCase()));
    b.title = (s.main ? "Эта роспись идёт в очередность. " : "") + "Схема на " + s.size;
    b.onclick = () => { slotT = s.t; picked = null; render(); };
    tabs.appendChild(b);
  });

  const s = S.slots.find((x) => x.t === slotT);
  $("slottitle").textContent = "Роспись с " + s.t + ":00 до " + s.until + ":00 · схема на " + s.size;
  const sz = $("size");
  sz.innerHTML = "";
  S.sizes.forEach((n) => { const o = el("option", null, String(n)); o.value = n; if (n === s.size) o.selected = true; sz.appendChild(o); });
  const here = new Set([...s.positions.map((p) => p.wid).filter((x) => x != null), ...s.left_out]);
  const aw = $("addwho");
  aw.innerHTML = "";
  aw.appendChild(el("option", null, "— выберите официанта —"));
  S.waiters.filter((x) => !here.has(x.wid)).forEach((x) => { const o = el("option", null, x.name); o.value = x.wid; aw.appendChild(o); });
  $("addbtn").textContent = "Добавить с " + s.t + ":00";
  applyZoom();
  const before = lastWhere[s.t] || {};
  const now = {};
  s.positions.forEach((p) => { if (p.wid != null) now[p.wid] = p.label; });
  lastWhere[s.t] = now;
  const plan = $("plan");
  plan.querySelectorAll(".chip, .target, .empty").forEach((n) => n.remove());
  const img = $("planimg");
  if (img.getAttribute("src") !== s.image) img.src = s.image;
  plan.classList.toggle("picking", !!picked);
  const hint = s.main && S.hints[String(s.t)] ? S.hints[String(s.t)] : null;
  const who = picked ? picked.wid : (drag && drag.moved ? drag.wid : null);
  const bad = hint && who != null ? (hint[String(who)] || {}) : {};
  s.positions.forEach((p) => {
    const tg = el("div", "target" + (bad[p.label] ? " bad" : (hint && who != null ? " good" : "")));
    if (bad[p.label]) { const h = el("span", "tlbl", bad[p.label]); tg.appendChild(h); }
    tg.style.left = (p.x * 100) + "%";
    tg.style.top = (p.y * 100) + "%";
    tg.dataset.label = p.label;
    tg.title = "Позиция " + p.label;
    tg.onclick = () => { if (picked) doMove(picked.wid, p.label); };
    plan.appendChild(tg);
    const top = (p.y * 100) + "%";
    if (p.wid == null) {
      const e = el("div", "empty", p.label + " пусто");
      e.style.left = (p.x * 100) + "%"; e.style.top = top;
      plan.appendChild(e);
      return;
    }
    const c = chip(p.wid, p.label);
    c.style.left = (p.x * 100) + "%"; c.style.top = top;
    if (p.changed) c.classList.add("changed");
    if (p.repeat) c.classList.add("repeat");
    if (before[p.wid] !== undefined && before[p.wid] !== p.label) c.classList.add("flash");
    plan.appendChild(c);
  });

  const bl = $("benchlist");
  bl.innerHTML = "";
  s.left_out.forEach((wid) => {
    const c = chip(wid, null);
    c.textContent = person(wid).name + (person(wid).hours ? " · " + person(wid).hours : "");
    bl.appendChild(c);
  });
  $("benchempty").classList.toggle("hidden", s.left_out.length > 0);
  $("bench").classList.toggle("picking", !!picked);

  const pc = $("personcard");
  pc.classList.toggle("hidden", !picked);
  if (picked) {
    $("pname").textContent = person(picked.wid).name;
    $("phours").textContent = (person(picked.wid).hours ? "Смена " + person(picked.wid).hours + ". " : "") +
      (s.main ? "Зелёным на схеме — куда можно, красным — повтор." : "Нажмите номер позиции, чтобы поставить туда.");
  }
  if (document.activeElement !== $("note")) $("note").value = S.note || "";
  const ll = $("latelist");
  ll.innerHTML = "";
  if (!S.lateness.length) ll.appendChild(el("div", null, "Сегодня отметок нет. Выберите официанта на схеме, чтобы отметить."));
  S.lateness.forEach((x) => {
    const row = el("div", "laterow");
    row.appendChild(el("span", null, x.name + " — " + (x.kind === "late" ? "опоздал(а), пришёл в " : "ушёл(ла) в ") + x.at));
    if (canEdit()) {
      const b = el("button", "btn small", "Удалить");
      b.type = "button";
      b.onclick = () => act("late_drop", { id: x.id });
      row.appendChild(b);
    }
    ll.appendChild(row);
  });
  const ch = $("checks");
  ch.innerHTML = "";
  S.checks.forEach((c) => {
    const d = el("div", "check " + c.level);
    d.appendChild(el("b", null, c.title));
    d.appendChild(el("span", null, c.text));
    ch.appendChild(d);
  });
  $("chtitle").textContent = "Изменено вручную: " + S.changes.length;
  const cg = $("changes");
  cg.innerHTML = "";
  (S.changes.length ? S.changes : ["Пока как было при открытии."]).forEach((t) => cg.appendChild(el("div", null, t)));
}

function short(name) { const w = name.split(" "); return w.length > 1 ? w[0] + " " + w[1][0] + "." : name; }
function chip(wid, label) {
  const c = el("button", "chip" + (picked && picked.wid === wid ? " picked" : ""));
  if (label) { c.appendChild(el("b", null, label)); c.appendChild(document.createTextNode(" " + short(person(wid).name))); }
  else c.textContent = person(wid).name;
  c.type = "button";
  c.title = person(wid).name + (person(wid).hours ? " (" + person(wid).hours + ")" : "") + " — перетащите или нажмите";
  c.dataset.wid = wid;
  c.addEventListener("pointerdown", (e) => startDrag(e, wid, label));
  return c;
}

async function doMove(wid, label) {
  picked = null;
  // сразу показать результат (как ответит сервер — заменим его точным состоянием)
  const s = S && S.slots.find((x) => x.t === slotT);
  if (s) {
    const from = s.positions.find((p) => p.wid === wid);
    const to = label == null ? null : s.positions.find((p) => p.label === label);
    if (to) { const holder = to.wid; to.wid = wid; to.changed = true; if (from) { from.wid = holder; from.changed = holder != null; } else if (holder != null) s.left_out.push(holder); }
    else if (from) { from.wid = null; s.left_out.push(wid); }
    s.left_out = s.left_out.filter((x) => x !== wid || !to);
    render();
  }
  await act("move", { t: slotT, wid: wid, label: label });
}

// --- перетаскивание (мышь и палец) ---
let drag = null;
function startDrag(e, wid, label) {
  if (e.button !== undefined && e.button !== 0) return;
  e.preventDefault();
  drag = { wid, label, x: e.clientX, y: e.clientY, moved: false, ghost: null, src: e.currentTarget };
  window.addEventListener("pointermove", onDragMove);
  window.addEventListener("pointerup", onDragEnd, { once: true });
  window.addEventListener("pointercancel", cancelDrag, { once: true });
}
function onDragMove(e) {
  if (!drag) return;
  if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 6) return;
  if (!drag.moved) {
    drag.moved = true;
    drag.ghost = el("div", "ghost", person(drag.wid).name);
    document.body.appendChild(drag.ghost);
    drag.src.classList.add("dragging");
    $("plan").classList.add("drag");
    paintHints(drag.wid);
  }
  drag.ghost.style.left = e.clientX + "px";
  drag.ghost.style.top = e.clientY + "px";
  const t = targetAt(e.clientX, e.clientY);
  document.querySelectorAll(".target.hot, .drop.hot").forEach((n) => n.classList.remove("hot"));
  if (t && t.node) t.node.classList.add("hot");
}
function targetAt(x, y) {
  const bench = $("bench").getBoundingClientRect();
  if (x >= bench.left && x <= bench.right && y >= bench.top && y <= bench.bottom) return { label: null, node: $("bench") };
  const plan = $("plan").getBoundingClientRect();
  if (x < plan.left || x > plan.right || y < plan.top || y > plan.bottom) return null;
  let best = null, bestD = Infinity;
  document.querySelectorAll("#plan .target").forEach((n) => {
    const r = n.getBoundingClientRect();
    const d = Math.hypot(x - (r.left + r.width / 2), y - (r.top + r.height / 2));
    if (d < bestD) { bestD = d; best = n; }
  });
  return best && bestD < 160 ? { label: best.dataset.label, node: best } : null;
}
function cancelDrag() {
  window.removeEventListener("pointermove", onDragMove);
  if (drag && drag.ghost) drag.ghost.remove();
  document.querySelectorAll(".target.hot, .drop.hot, .chip.dragging").forEach((n) => n.classList.remove("hot", "dragging"));
  $("plan").classList.remove("drag");
  drag = null;
}
function onDragEnd(e) {
  window.removeEventListener("pointermove", onDragMove);
  const d = drag;
  if (!d) return;
  if (!d.moved) {  // нажатие — выбрать / снять выбор
    cancelDrag();
    picked = picked && picked.wid === d.wid ? null : { wid: d.wid };
    render();
    return;
  }
  const t = targetAt(e.clientX, e.clientY);
  cancelDrag();
  if (t && t.label !== d.label) doMove(d.wid, t.label);
}

// --- размер схемы на экране ---
let zoom = Number(localStorage.getItem("rospisZoom") || 100);
function applyZoom() {
  $("plan").style.width = zoom + "%";
  $("plan").style.setProperty("--chip", Math.round(15 * Math.max(1, zoom / 100) ** 0.5) + "px");
  $("zval").textContent = zoom + "%";
}
function setZoom(z) { zoom = Math.min(250, Math.max(100, z)); localStorage.setItem("rospisZoom", zoom); applyZoom(); }
$("zin").onclick = () => setZoom(zoom + 25);
$("zout").onclick = () => setZoom(zoom - 25);
$("size").onchange = () => act("resize", { t: slotT, size: Number($("size").value) });
$("addbtn").onclick = () => {
  const wid = Number($("addwho").value);
  if (!wid) { toast("Выберите официанта в списке.", true); return; }
  act("add", { t: slotT, wid });
};

function paintHints(wid) {
  const s = S.slots.find((x) => x.t === slotT);
  const hint = s && s.main && S.hints[String(s.t)] ? S.hints[String(s.t)][String(wid)] || {} : null;
  document.querySelectorAll("#plan .target").forEach((n) => {
    n.classList.remove("bad", "good");
    n.querySelectorAll(".tlbl").forEach((x) => x.remove());
    if (!hint) return;
    const why = hint[n.dataset.label];
    n.classList.add(why ? "bad" : "good");
    if (why) n.appendChild(el("span", "tlbl", why));
  });
}

// --- опоздания, заметка, сравнение ---
$("latebtn").onclick = () => picked && act("late", { wid: picked.wid, kind: "late", at: $("lateat").value });
$("earlybtn").onclick = () => picked && act("late", { wid: picked.wid, kind: "early", at: $("earlyat").value });
$("awaybtn").onclick = () => {
  if (!picked) return;
  const name = person(picked.wid).name;
  if (confirm(name + " не вышел(ла) — убрать из всех росписей дня?")) act("command", { text: "убери " + name.split(" ")[0] });
};
$("notesave").onclick = () => act("note", { text: $("note").value });
let cmpSeed = 1;
async function showCompare(seed) {
  if (!S) return;
  let C;
  document.body.style.cursor = "progress";
  try { C = await api("/api/compare?d=" + S.day + "&seed=" + seed); }
  catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  finally { document.body.style.cursor = ""; }
  cmpSeed = C.seed;
  $("cmpcard").classList.remove("hidden");
  const st = $("cmpstats");
  st.innerHTML = "";
  [["Повторы позиций", "repeats"], ["Переходы за смену", "moves"], ["Без позиции", "left_out"]].forEach(([k, f]) => {
    const c = el("div", "cmpstat");
    c.appendChild(el("span", "k", k));
    const better = C.alt[f] < C.current[f], worse = C.alt[f] > C.current[f];
    c.appendChild(el("span", "v", C.current[f] + "  →  " + C.alt[f]));
    c.appendChild(el("span", "d " + (better ? "good" : worse ? "bad" : ""), better ? "у бота меньше" : worse ? "у бота больше" : "одинаково"));
    st.appendChild(c);
  });
  const t = $("cmptable");
  t.innerHTML = "";
  const hr = el("tr");
  ["Официант", "Сейчас (" + C.cur_slots.length + " росписей)", "Вариант бота №" + C.seed + " (" + C.alt_slots.length + ")"].forEach((h) => { const th = el("th", null, h); th.scope = "col"; hr.appendChild(th); });
  const th = el("thead"); th.appendChild(hr); t.appendChild(th);
  const tb = el("tbody");
  C.rows.forEach((r) => {
    const tr = el("tr", r.diff ? "diff" : "");
    const h = el("th", null, r.name); h.scope = "row"; tr.appendChild(h);
    tr.appendChild(el("td", null, r.cur));
    tr.appendChild(el("td", null, r.alt));
    tb.appendChild(tr);
  });
  t.appendChild(tb);
  $("cmpcard").scrollIntoView({ behavior: "smooth", block: "start" });
}
$("cmpbtn").onclick = () => showCompare(cmpSeed);
$("cmpnext").onclick = () => showCompare(cmpSeed + 1);
$("cmpclose").onclick = () => $("cmpcard").classList.add("hidden");
$("cmptake").onclick = async () => { if (await act("take_alt", { seed: cmpSeed })) $("cmpcard").classList.add("hidden"); };

// --- кнопки ---
$("bench").addEventListener("click", (e) => { if (picked && !e.target.closest(".chip")) doMove(picked.wid, null); });
$("undo").onclick = () => act("undo");
$("reset").onclick = () => { if (confirm("Сбросить все неутверждённые правки этого дня?")) act("reset"); };
$("variant").onclick = () => { if (!S || !S.dirty || confirm("Бот составит другой вариант, ваши правки можно будет вернуть кнопкой «Отменить ход». Продолжить?")) act("variant"); };
$("approve").onclick = () => {
  const bad = S.checks.filter((c) => c.level === "err").map((c) => c.title);
  if (bad.length && !confirm(bad.join("\n") + "\n\nВсё равно утвердить?")) return;
  act("approve");
};
$("prev").onclick = () => shift(-1);
$("next").onclick = () => shift(1);
$("date").onchange = () => { if ($("date").value) load($("date").value); };
function shift(n) { load(addDays(S ? S.day : dayFromUrl(), n)); }
$("sendtg").onclick = async () => {
  if (!S) return;
  try { const r = await api("/api/send", { d: S.day }); toast(r.message); } catch (e) { if (e.message !== "login") toast(e.message, true); }
};
$("cmdform").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("cmd").value.trim();
  if (!text) return;
  if (await act("command", { text })) $("cmd").value = "";
};
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && picked) { picked = null; render(); } });

(async function init() {
  const me = loadMe();
  load(dayFromUrl());  // одновременно с «кто я» — на один запрос быстрее
  try {
    await me;
    if (S) render();
    if (!canEdit()) toast("У вас доступ «только просмотр»: менять роспись нельзя.");
  } catch (e) { return; }
})();
