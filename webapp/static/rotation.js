"use strict";
// Очередность: люди × даты, по 2 недели.
let last = new URLSearchParams(location.search).get("last") || iso(new Date());

async function load() {
  const first = addDays(last, -13);
  let R;
  try { R = await api("/api/rotation?first=" + first + "&last=" + last); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  history.replaceState(null, "", "?last=" + last);
  $("title").textContent = "Очередность " + ddmm(first) + " – " + ddmm(last);
  const approved = new Set(R.approved);
  const t = el("table", "grid rot");
  const hr = el("tr");
  const th0 = el("th", null, "Официант"); th0.scope = "col"; hr.appendChild(th0);
  R.dates.forEach((d, i) => {
    const th = el("th", approved.has(d) ? "ok" : ""); th.scope = "col";
    const a = el("a", null, R.weekdays[i] + " " + R.labels[i]); a.href = "/?d=" + d;
    a.title = approved.has(d) ? "Утверждена в боте / на сайте" : "До бота или не утверждена";
    th.appendChild(a); hr.appendChild(th);
  });
  const thead = el("thead"); thead.appendChild(hr); t.appendChild(thead);
  const tb = el("tbody");
  R.rows.forEach((r) => {
    const tr = el("tr");
    const th = el("th", null); th.scope = "row";
    const a = el("a", null, r.name); a.href = "/waiters?wid=" + r.wid; th.appendChild(a); tr.appendChild(th);
    r.cells.forEach((c) => {
      const td = el("td");
      if (c.short) {
        const s = el("span", "pill" + (c.src ? " manual" : ""), c.short);
        if (c.long) s.title = c.long;
        td.appendChild(s);
      }
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  });
  t.appendChild(tb);
  $("table").innerHTML = "";
  $("table").appendChild(R.rows.length ? t : el("p", "muted", "За эти дни записей нет."));
}

$("prev").onclick = () => { last = addDays(last, -14); load(); };
$("next").onclick = () => { last = addDays(last, 14); load(); };
(async () => { try { await loadMe(); } catch (e) { return; } load(); })();
