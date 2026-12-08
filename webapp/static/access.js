"use strict";
// Доступы: кто входит на сайт, роли, кому приходят напоминания и отчёты.
function render(A) {
  const t = el("table", "grid");
  const hr = el("tr");
  ["Кто", "Роль на сайте", "Напоминания", "Отчёты", "Был на сайте", "Личная ссылка"].forEach((h) => { const th = el("th", null, h); th.scope = "col"; hr.appendChild(th); });
  const thead = el("thead"); thead.appendChild(hr); t.appendChild(thead);
  const tb = el("tbody");
  A.people.forEach((p) => {
    const tr = el("tr");
    const th = el("th", null, p.name); th.scope = "row"; tr.appendChild(th);
    const td = el("td");
    if (ME.role === "owner" && !p.owner) {
      const s = el("select", "select");
      s.setAttribute("aria-label", "Роль: " + p.name);
      ["manager", "viewer"].forEach((r) => { const o = el("option", null, A.roles[r]); o.value = r; if (p.role === r) o.selected = true; s.appendChild(o); });
      s.onchange = async () => {
        try { render(await api("/api/role", { id: p.id, role: s.value })); toast("Сохранено: " + p.name + " — " + A.roles[s.value] + "."); }
        catch (e) { if (e.message !== "login") toast(e.message, true); }
      };
      td.appendChild(s);
    } else td.appendChild(el("span", "pill " + (p.owner ? "long" : ""), A.roles[p.role]));
    tr.appendChild(td);
    tr.appendChild(el("td", null, p.reminders ? "да (22:00 и 7:00)" : "нет"));
    tr.appendChild(el("td", null, p.reports ? "да" : "нет"));
    tr.appendChild(el("td", null, p.site ? "да" : "ещё нет"));
    const li = el("td");
    if (ME.role === "owner") {
      const b = el("button", "btn small", p.invite ? "Новая ссылка" : "Выдать ссылку");
      b.type = "button";
      b.onclick = async () => {
        if (p.invite && !confirm("Выдать новую ссылку для " + p.name + "? Прежняя перестанет работать.")) return;
        try { const r = await api("/api/invite", { id: p.id }); render(r); showInvite(p.name, r.invite); }
        catch (e) { if (e.message !== "login") toast(e.message, true); }
      };
      li.appendChild(b);
      if (p.invite) {
        li.appendChild(el("span", "muted inv", " до " + p.invite + " "));
        const x = el("button", "btn small danger", "Отменить");
        x.type = "button";
        x.onclick = async () => {
          if (!confirm("Отменить ссылку " + p.name + "? Уже вошедшие на сайт останутся в системе до выхода.")) return;
          try { render(await api("/api/invite", { id: p.id, revoke: true })); toast("Ссылка отменена."); }
          catch (e) { if (e.message !== "login") toast(e.message, true); }
        };
        li.appendChild(x);
      }
    } else li.textContent = p.invite ? "действует до " + p.invite : "—";
    tr.appendChild(li);
    tb.appendChild(tr);
  });
  t.appendChild(tb);
  $("table").innerHTML = "";
  $("table").appendChild(t);
}
function showInvite(name, inv) {
  const box = $("invite");
  box.classList.remove("hidden");
  box.innerHTML = "";
  box.appendChild(el("h2", null, "Личная ссылка: " + name));
  box.appendChild(el("p", "muted", "Действует до " + inv.until + ". По ней сразу входит " + name + " — с телефона и компьютера. Отправьте лично, не в общий чат."));
  const row = el("div", "cmdrow");
  const inp = el("input");
  inp.value = inv.url; inp.readOnly = true; inp.setAttribute("aria-label", "Ссылка");
  const b = el("button", "btn main", "Скопировать");
  b.type = "button";
  b.onclick = async () => { inp.select(); try { await navigator.clipboard.writeText(inv.url); } catch (e) { document.execCommand("copy"); } b.textContent = "Скопировано"; };
  row.appendChild(inp); row.appendChild(b);
  box.appendChild(row);
}

function drawPerma(A) {
  const box = $("perma");
  box.innerHTML = "";
  box.appendChild(el("h2", null, "Постоянные ссылки"));
  box.appendChild(el("p", "muted", "Работают всегда, пока вы их не замените. Открыл ссылку — сразу на сайте, без бота и паролей. Можно сохранить в закладки."));
  [["shared", "Общая — для рабочего компьютера в ресторане", "Входит как «Рабочий компьютер» с правами менеджера зала. Менеджер выбирает себя в меню слева — в журнале будет видно, кто что менял."],
   ["admin", "Моя — администратора", "Входит как владелец: журнал, доступы, макеты, откат версий. Никому не пересылайте."]].forEach(([kind, title, hint]) => {
    const row = el("div", "permarow");
    row.appendChild(el("b", null, title));
    row.appendChild(el("span", "muted", hint));
    const line = el("div", "cmdrow");
    const inp = el("input");
    inp.readOnly = true; inp.value = A.perma[kind] || "ещё не создана"; inp.setAttribute("aria-label", title);
    line.appendChild(inp);
    if (A.perma[kind]) {
      const c = el("button", "btn", "Скопировать");
      c.type = "button";
      c.onclick = async () => { inp.select(); try { await navigator.clipboard.writeText(inp.value); } catch (e) { document.execCommand("copy"); } c.textContent = "Скопировано"; };
      line.appendChild(c);
    }
    const n = el("button", A.perma[kind] ? "btn danger" : "btn main", A.perma[kind] ? "Заменить" : "Создать");
    n.type = "button";
    n.onclick = async () => {
      if (A.perma[kind] && !confirm("Выпустить новую ссылку? Прежняя сразу перестанет работать — тем, кто ею пользовался, нужно будет дать новую.")) return;
      try { const r = await api("/api/permalink", { kind }); drawPerma(r); toast(r.message); } catch (e) { if (e.message !== "login") toast(e.message, true); }
    };
    line.appendChild(n);
    row.appendChild(line);
    box.appendChild(row);
  });
}

(async () => {
  try { await loadMe(); const A = await api("/api/access"); render(A); drawPerma(A); } catch (e) { if (e.message !== "login") toast(e.message, true); }
})();
