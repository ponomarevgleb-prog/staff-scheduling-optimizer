"use strict";
// Справедливость: доля смен на горячих зонах.
async function load() {
  let F;
  try { F = await api("/api/fairness?days=" + $("days").value); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  $("sub").textContent = "Горячие зоны: " + F.hot.join(", ") + " · за " + F.days + " дней · среднее по залу — " + Math.round(F.avg * 100) + "% смен";
  const box = $("rows");
  box.innerHTML = "";
  if (!F.people.length) { box.appendChild(el("p", "muted", "За период записей нет.")); return; }
  const max = Math.max(F.avg * 2, ...F.people.map((p) => p.share), 0.01);
  F.people.forEach((p) => {
    const row = el("div", "bar fair");
    const a = el("a", "name", p.name); a.href = "/waiters?wid=" + p.wid;
    row.appendChild(a);
    row.appendChild(el("span", "lbl2", p.hot + " из " + p.shifts));
    const track = el("span", "track");
    const fill = el("span", "fill " + p.level);
    fill.style.width = (p.share / max * 100) + "%";
    track.appendChild(fill);
    const avg = el("span", "avg"); avg.style.left = (F.avg / max * 100) + "%";
    track.appendChild(avg);
    row.appendChild(track);
    row.appendChild(el("span", "val", Math.round(p.share * 100) + "%" + (p.level === "high" ? " · много" : p.level === "low" ? " · мало" : "")));
    box.appendChild(row);
  });
}
$("days").onchange = load;
(async () => { try { await loadMe(); } catch (e) { return; } load(); })();
