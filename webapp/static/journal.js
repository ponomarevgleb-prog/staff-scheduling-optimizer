"use strict";
// Журнал действий и возврат прежних версий росписи.
let group = "";
let lastId = null;
const DAY_ACTIONS = new Set(["approve", "command", "swap", "absent", "rollback", "draft", "again", "off"]);
const KIND = { approve: "ok", rollback: "ok", command_fail: "bad", error: "bad", sync_error: "bad", denied: "bad", auto_plan_error: "bad" };

async function load(more) {
  let J;
  try { J = await api("/api/journal?group=" + group + (more && lastId ? "&before=" + lastId : "")); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  const box = $("events");
  if (!more) box.innerHTML = "";
  J.events.forEach((e) => {
    const row = el("div", "event");
    row.appendChild(el("span", "ts", e.ts.slice(8, 10) + "." + e.ts.slice(5, 7) + " " + e.ts.slice(11, 16)));
    row.appendChild(el("span", "who", e.who));
    row.appendChild(el("span", "tag " + (KIND[e.action] || ""), e.label));
    const det = el("span", "det", (e.day ? "на " + ddmm(e.day) + (e.details ? " · " : "") : "") + (e.details || ""));
    row.appendChild(det);
    if (e.day && DAY_ACTIONS.has(e.action)) {
      const b = el("button", "btn small", "Версии дня");
      b.type = "button";
      b.onclick = () => versions(e.day);
      row.appendChild(b);
    }
    box.appendChild(row);
  });
  if (J.events.length) lastId = J.events[J.events.length - 1].id;
  $("more").classList.toggle("hidden", J.events.length < 100);
  if (!box.children.length) box.appendChild(el("p", "muted", "Записей нет."));
}

async function versions(day) {
  let V;
  try { V = await api("/api/versions?d=" + day); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  $("vercard").classList.remove("hidden");
  $("vertitle").textContent = "Версии росписи " + V.title;
  const box = $("versions");
  box.innerHTML = "";
  if (V.current) {
    const r = el("div", "version cur");
    r.appendChild(el("b", null, "Сейчас: утверждена " + V.current.approved_at.slice(0, 16) + ", " + (V.current.approved_by || "—")));
    const a = el("a", "btn small", "Открыть"); a.href = "/?d=" + V.day; r.appendChild(a);
    box.appendChild(r);
  }
  if (!V.versions.length) box.appendChild(el("p", "muted", "Прежних версий нет."));
  V.versions.forEach((v) => {
    const r = el("div", "version");
    r.appendChild(el("span", null, "Утверждена " + v.approved_at.slice(0, 16) + ", " + (v.approved_by || "—") + " · заменена " + v.replaced_at.slice(0, 16)));
    if (canEdit()) {
      const b = el("button", "btn small", "Вернуть эту версию");
      b.type = "button";
      b.onclick = async () => {
        if (!confirm("Вернуть эту версию росписи? Она запишется в архив и очередность заново.")) return;
        try { await api("/api/rollback", { id: v.id }); toast("Версия возвращена."); versions(day); load(false); }
        catch (e) { if (e.message !== "login") toast(e.message, true); }
      };
      r.appendChild(b);
    }
    box.appendChild(r);
  });
}

document.querySelectorAll(".filter").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".filter").forEach((x) => x.classList.toggle("sel", x === b));
  group = b.dataset.g; lastId = null; load(false);
});
$("more").onclick = () => load(true);
(async () => { try { await loadMe(); } catch (e) { return; } load(false); })();
