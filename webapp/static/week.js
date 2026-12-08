"use strict";
// Неделя: расписание из Google, люди в зале к часу, черновик бота по заявкам.
let W = null;
let monday = new URLSearchParams(location.search).get("m") || null;

function table(head, rows) {
  const t = el("table", "grid");
  const tr = el("tr");
  head.forEach((h) => { const th = el("th", null); if (h instanceof Node) th.appendChild(h); else th.textContent = h; th.scope = "col"; tr.appendChild(th); });
  const thead = el("thead"); thead.appendChild(tr); t.appendChild(thead);
  const tb = el("tbody");
  rows.forEach((r) => tb.appendChild(r));
  t.appendChild(tb);
  return t;
}

function cellClass(v) {
  if (!v) return "off";
  const m = v.match(/^(\d+)-(\d+)$/);
  if (m && Number(m[2]) - Number(m[1]) >= 12) return "long";
  return m ? "" : "note";
}

function render() {
  $("title").textContent = "Неделя " + ddmm(W.dates[0]) + " – " + ddmm(W.dates[6]);
  history.replaceState(null, "", "?m=" + W.monday);
  if (W.work_link) { $("gsheet").href = W.work_link; $("gsheet").classList.remove("hidden"); }
  $("plan").classList.toggle("hidden", !W.can_plan || !canEdit());
  const head = ["Официант", ...W.days.map((d, i) => { const a = el("a", null, d); a.href = "/?d=" + W.dates[i]; return a; })];
  const rows = W.people.map((p) => {
    const tr = el("tr");
    const th = el("th", null, p.name); th.scope = "row"; tr.appendChild(th);
    p.cells.forEach((v) => { const td = el("td"); td.appendChild(el("span", "pill " + cellClass(v), v || "вых")); tr.appendChild(td); });
    return tr;
  });
  W.coverage.forEach((c) => {
    const tr = el("tr", "cov");
    const th = el("th", null, "в " + c.t + ":00"); th.scope = "row"; tr.appendChild(th);
    c.cells.forEach((x) => {
      const td = el("td");
      td.appendChild(el("span", "pill " + (x.short ? "short" : "ok"), x.fact + (x.norm != null ? " / " + x.norm : "")));
      tr.appendChild(td);
    });
    rows.push(tr);
  });
  $("sched").innerHTML = "";
  $("sched").appendChild(W.has ? table(head, rows) : el("p", "muted", "Расписания на эту неделю ещё нет в Google-таблице."));

  const pc = $("plancard");
  pc.classList.toggle("hidden", !W.plan);
  if (!W.plan) return;
  $("plantitle").textContent = W.plan.title;
  $("planmade").textContent = W.plan.made;
  $("legend").textContent = W.plan.legend;
  const prows = W.plan.people.map((p) => {
    const tr = el("tr");
    const th = el("th", null, p.name); th.scope = "row"; tr.appendChild(th);
    p.cells.forEach((v, i) => {
      const mark = p.marks[String(i)];
      const td = el("td");
      td.appendChild(el("span", "pill " + (mark === "missed" ? "missed" : mark === "off" ? "off" : cellClass(v)), v || "вых"));
      tr.appendChild(td);
    });
    tr.appendChild(el("td", "comment", p.comment));
    return tr;
  });
  W.plan.coverage.forEach((c) => {
    const tr = el("tr", "cov");
    const th = el("th", null, c.label); th.scope = "row"; tr.appendChild(th);
    c.cells.forEach((v, i) => { const td = el("td"); td.appendChild(el("span", "pill " + (c.marks[String(i)] ? "short" : "ok"), v)); tr.appendChild(td); });
    tr.appendChild(el("td"));
    prows.push(tr);
  });
  $("plantable").innerHTML = "";
  $("plantable").appendChild(table(["Официант", ...W.days, "Комментарий бота"], prows));
}

// --- росписи на неделю ---
async function loadDays() {
  let R;
  try { R = await api("/api/weekdays?m=" + monday); } catch (e) { return; }
  drawDays(R.days);
}
function drawDays(days) {
  const box = $("weekdays");
  box.innerHTML = "";
  days.forEach((d) => box.appendChild(dayCard(d)));
  window._days = days;
}
function dayCard(d) {
  const c = el("div", "wday " + d.status);
  const head = el("div", "wdhead");
  head.appendChild(el("b", null, d.title));
  head.appendChild(el("span", "wdst", d.status === "approved" ? "утверждена" : d.status === "draft" ? "черновик" : d.status === "empty" ? "нет смен" : "не составлена"));
  c.appendChild(head);
  c.appendChild(el("div", "wdtext", d.text));
  if (d.slots) {
    c.appendChild(el("div", "wdslots", d.slots.join("  ·  ")));
    const m = el("div", "wdm");
    [["повторы", d.repeats], ["переходы", d.moves], ["пустые", d.empty], ["без позиции", d.left_out]].forEach(([k, v]) => {
      m.appendChild(el("span", "pill " + (v && (k === "повторы" || k === "пустые") ? "short" : v ? "note" : "ok"), k + " " + v));
    });
    c.appendChild(m);
  }
  if (d.status !== "empty") {
    const row = el("div", "wdact");
    const a = el("a", "btn small", "Открыть");
    a.href = "/?d=" + d.day;
    row.appendChild(a);
    if (d.status === "draft" && canEdit()) {
      const b = el("button", "btn small main", "Утвердить");
      b.type = "button";
      b.onclick = () => approveDay(d, b);
      row.appendChild(b);
    }
    c.appendChild(row);
  }
  return c;
}
async function approveDay(d, btn) {
  if (d.empty && !confirm(d.title + ": есть пустые позиции. Всё равно утвердить?")) return false;
  if (btn) btn.disabled = true;
  try { await api("/api/approve", { d: d.day }); } catch (e) { if (e.message !== "login") toast(d.title + ": " + e.message, true); return false; }
  const fresh = await api("/api/weekday", { d: d.day });
  window._days = window._days.map((x) => x.day === d.day ? fresh : x);
  drawDays(window._days);
  return true;
}
$("mkweek").onclick = async () => {
  const b = $("mkweek");
  b.disabled = true;
  let n = 0;
  for (const d of window._days || []) {
    if (d.status === "empty" || d.status === "approved") continue;
    b.textContent = "Составляю " + d.title + "…";
    try {
      const fresh = await api("/api/weekday", { d: d.day });
      window._days = window._days.map((x) => x.day === d.day ? fresh : x);
      drawDays(window._days);
      n++;
    } catch (e) { if (e.message !== "login") toast(d.title + ": " + e.message, true); }
  }
  b.disabled = false;
  b.textContent = "Составить черновики на неделю";
  toast(n ? "Готово: черновиков — " + n + ". Откройте день, чтобы посмотреть и поправить, или утвердите." : "Составлять нечего: дни уже утверждены или нет расписания.");
};
$("okweek").onclick = async () => {
  const drafts = (window._days || []).filter((d) => d.status === "draft");
  if (!drafts.length) { toast("Черновиков нет — сначала «Составить черновики на неделю».", true); return; }
  const rep = drafts.filter((d) => d.repeats || d.empty).map((d) => d.title).join(", ");
  if (!confirm("Утвердить " + drafts.length + " черновик(ов)?" + (rep ? "\nЕсть повторы или пустые позиции: " + rep : ""))) return;
  let ok = 0;
  for (const d of drafts) { if (await approveDay({ ...d, empty: 0 })) ok++; }
  toast("Утверждено дней: " + ok + ".");
};

async function load(m) {
  try { W = await api("/api/week" + (m ? "?m=" + m : "")); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  monday = W.monday;
  render();
  loadDays();
}

$("prev").onclick = () => load(addDays(monday, -7));
$("next").onclick = () => load(addDays(monday, 7));
$("plan").onclick = async () => {
  const b = $("plan");
  b.disabled = true; b.textContent = "Составляю… (до минуты)";
  try { W = await api("/api/week/plan", { m: monday }); render(); toast("Черновик готов" + (W.work_link ? " и записан в рабочую таблицу." : ".")); }
  catch (e) { if (e.message !== "login") toast(e.message, true); }
  finally { b.disabled = false; b.textContent = "Составить черновик по заявкам"; }
};

(async () => { try { await loadMe(); } catch (e) { return; } load(monday); })();
