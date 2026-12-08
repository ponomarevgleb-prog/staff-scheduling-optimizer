"use strict";
// Карточка официанта: смены, повторы, переходы, позиции, «давно не был».
const params = new URLSearchParams(location.search);

function stat(k, v, d) {
  const c = el("div", "card stat");
  c.appendChild(el("span", "k", k));
  c.appendChild(el("span", "v", String(v)));
  if (d) c.appendChild(el("span", "d", d));
  return c;
}

async function show() {
  const wid = $("who").value;
  if (!wid) return;
  history.replaceState(null, "", "?wid=" + wid + "&days=" + $("days").value);
  let C;
  try { C = await api("/api/waiter?wid=" + wid + "&days=" + $("days").value); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  $("title").textContent = C.name;
  const st = $("stats");
  st.innerHTML = "";
  st.appendChild(stat("Смен", C.shifts, ddmm(C.first) + " – " + ddmm(C.last)));
  st.appendChild(stat("Повторы позиции", C.repeats, C.repeats ? "смен с повтором" : "нет"));
  st.appendChild(stat("Переходы за смену", C.moves, "смена зоны внутри смены"));
  const lt = C.lateness.filter((x) => x.kind === "late").length, er = C.lateness.length - lt;
  st.appendChild(stat("Опоздания / уходы раньше", lt + " / " + er,
    C.lateness.slice(-3).map((x) => ddmm(x.day) + (x.kind === "late" ? " пришёл " : " ушёл ") + x.at).join(", ") || "не было"));
  st.appendChild(stat("Давно не был на", C.longest.n, C.longest.since == null ? "ни разу за период" : C.longest.since + " дн. назад"));

  const cal = $("cal");
  cal.innerHTML = "";
  ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"].forEach((w) => cal.appendChild(el("div", "wd", w)));
  let d = C.first;
  const lead = (new Date(d + "T12:00:00").getDay() + 6) % 7;
  for (let i = 0; i < lead; i++) cal.appendChild(el("div", "day blank"));
  while (d <= C.last) {
    const x = C.calendar[d];
    const c = el("a", "day" + (x ? " on" : "") + (x && x.repeat ? " rep" : "") + (x && x.move ? " mv" : ""));
    c.href = "/?d=" + d;
    c.appendChild(el("span", "n", d.slice(8, 10)));
    c.appendChild(el("span", "v", x ? x.short : ""));
    if (x && x.long) c.title = x.long;
    cal.appendChild(c);
    d = addDays(d, 1);
  }

  const bars = $("bars");
  bars.innerHTML = "";
  const max = Math.max(1, ...C.positions.map((p) => p.count));
  C.positions.forEach((p) => {
    const row = el("div", "bar");
    row.appendChild(el("span", "lbl", String(p.n)));
    const track = el("span", "track");
    const fill = el("span", "fill" + (p.since == null || p.since > 21 ? " old" : ""));
    fill.style.width = (p.count / max * 100) + "%";
    track.appendChild(fill);
    row.appendChild(track);
    row.appendChild(el("span", "val", p.count + (p.since == null ? " · не был" : p.since > 21 ? " · " + p.since + " дн." : "")));
    bars.appendChild(row);
  });
}

(async () => {
  try { await loadMe(); } catch (e) { return; }
  const list = await api("/api/waiters");
  const sel = $("who");
  list.waiters.forEach((w) => { const o = el("option", null, w.name); o.value = w.wid; sel.appendChild(o); });
  if (params.get("wid")) sel.value = params.get("wid");
  if (params.get("days")) $("days").value = params.get("days");
  sel.onchange = show;
  $("days").onchange = show;
  show();
})();
