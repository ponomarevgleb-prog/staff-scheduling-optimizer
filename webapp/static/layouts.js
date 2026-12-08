"use strict";
// Макеты: схемы зала, перенос подписей зон мышкой, номера позиций, новая схема, скачивание.
let L = null;          // {layouts: [...], custom: [...]}
let size = Number(new URLSearchParams(location.search).get("size")) || null;
let edit = null;       // {size, from, image, positions: [{label, covers, x, y}], dirty}
let sel = null;        // индекс выбранной зоны
let zoom = Number(localStorage.getItem("rospisZoom") || 100);

function base(n) { return L.layouts.find((x) => x.size === n); }

function open(n, from) {
  const src = base(from || n);
  edit = { size: n, from: from || null, image: src.image,
           positions: src.positions.map((p) => ({ label: p.label, covers: p.covers.slice(), x: p.x, y: p.y })), dirty: !!from };
  size = n; sel = null;
  history.replaceState(null, "", "?size=" + n);
  render();
}

function problems() {
  const errs = [], warns = [];
  const labels = edit.positions.map((p) => p.label);
  if (edit.positions.length !== edit.size) errs.push("Зон " + edit.positions.length + ", а схема на " + edit.size + " человек — должно совпадать.");
  if (new Set(labels).size !== labels.length) errs.push("Есть одинаковые подписи зон.");
  edit.positions.forEach((p) => { if (!p.covers.length) errs.push("У зоны «" + p.label + "» не отмечены номера позиций."); });
  const cnt = {};
  edit.positions.forEach((p) => p.covers.forEach((n) => { cnt[n] = (cnt[n] || 0) + 1; }));
  const miss = []; for (let n = 1; n <= 12; n++) if (!cnt[n]) miss.push(n);
  if (miss.length) warns.push("Не покрыты номера: " + miss.join(", ") + " — в очередность они не попадут.");
  const dbl = Object.keys(cnt).filter((n) => cnt[n] > 1);
  if (dbl.length) warns.push("Номер в двух зонах: " + dbl.join(", ") + " (так бывает: «5» в «3/5» и «6/5»).");
  return { errs, warns };
}

function render() {
  const owner = ME.role === "owner";
  document.body.classList.toggle("is-owner", owner);
  const box = $("sizes");
  box.innerHTML = "";
  L.layouts.forEach((x) => {
    const b = el("button", "sizebtn" + (x.size === size ? " sel" : ""));
    b.type = "button";
    b.appendChild(el("span", null, "на " + x.size));
    b.appendChild(el("small", null, L.custom.includes(x.size) ? "изменена на сайте" : "из Excel"));
    b.onclick = () => { if (edit && edit.dirty && !confirm("Изменения не сохранены. Перейти?")) return; open(x.size); };
    box.appendChild(b);
  });
  $("schemetitle").textContent = "Схема на " + edit.size + (edit.from ? " (новая, из схемы на " + edit.from + ")" : "") + (edit.dirty ? " · не сохранено" : "");
  $("png").href = "/api/layouts/png?size=" + edit.size;
  $("png").classList.toggle("hidden", !!edit.from);
  $("resetbtn").classList.toggle("hidden", !L.custom.includes(edit.size) || !!edit.from);
  $("save").disabled = !edit.dirty;

  const plan = $("plan");
  plan.style.width = zoom + "%";
  $("zval").textContent = zoom + "%";
  if ($("planimg").getAttribute("src") !== edit.image) $("planimg").src = edit.image;
  plan.querySelectorAll(".zmark").forEach((n) => n.remove());
  edit.positions.forEach((p, i) => {
    const m = el("button", "zmark" + (i === sel ? " sel" : ""), p.label);
    m.type = "button";
    m.style.left = (p.x * 100) + "%";
    m.style.top = (p.y * 100) + "%";
    m.title = "Номера: " + (p.covers.join(", ") || "—");
    if (owner) m.addEventListener("pointerdown", (e) => dragMark(e, i));
    else m.onclick = () => { sel = i; render(); };
    plan.appendChild(m);
  });

  const zc = $("zonecard");
  zc.classList.toggle("hidden", sel == null);
  if (sel != null) {
    const p = edit.positions[sel];
    $("zlabel").value = p.label;
    $("zlabel").disabled = !owner;
    const g = $("znums");
    g.innerHTML = "";
    for (let n = 1; n <= 13; n++) {
      const b = el("button", "num" + (p.covers.includes(n) ? " on" : ""), String(n));
      b.type = "button";
      b.setAttribute("aria-pressed", p.covers.includes(n) ? "true" : "false");
      b.disabled = !owner;
      b.onclick = () => {
        p.covers = p.covers.includes(n) ? p.covers.filter((x) => x !== n) : [...p.covers, n].sort((a, b) => a - b);
        changed();
      };
      g.appendChild(b);
    }
    $("zdel").classList.toggle("hidden", !owner);
  }

  const pr = problems();
  const ch = $("checks");
  ch.innerHTML = "";
  pr.errs.forEach((t) => { const d = el("div", "check err"); d.appendChild(el("b", null, t)); ch.appendChild(d); });
  pr.warns.forEach((t) => { const d = el("div", "check warn"); d.appendChild(el("b", null, t)); ch.appendChild(d); });
  if (!pr.errs.length && !pr.warns.length) { const d = el("div", "check ok"); d.appendChild(el("b", null, "Всё в порядке: зон " + edit.size + ", номера 1–12 покрыты.")); ch.appendChild(d); }
}

function changed() { edit.dirty = true; render(); }

function dragMark(e, i) {
  e.preventDefault();
  const plan = $("plan").getBoundingClientRect();
  const p = edit.positions[i];
  const start = { x: e.clientX, y: e.clientY, px: p.x, py: p.y };
  let moved = false;
  const node = e.currentTarget;
  const move = (ev) => {
    const dx = ev.clientX - start.x, dy = ev.clientY - start.y;
    if (!moved && Math.hypot(dx, dy) < 4) return;
    moved = true;
    p.x = Math.min(1, Math.max(0, start.px + dx / plan.width));
    p.y = Math.min(1, Math.max(0, start.py + dy / plan.height));
    node.style.left = (p.x * 100) + "%";
    node.style.top = (p.y * 100) + "%";
  };
  const up = () => {
    window.removeEventListener("pointermove", move);
    sel = i;
    if (moved) edit.dirty = true;
    render();
  };
  window.addEventListener("pointermove", move);
  window.addEventListener("pointerup", up, { once: true });
}

$("zlabel").oninput = () => {
  const p = edit.positions[sel];
  p.label = $("zlabel").value.trim() || "?";
  const nums = (p.label.match(/\d+/g) || []).map(Number).filter((n) => n >= 1 && n <= 13);
  if (nums.length) p.covers = [...new Set(nums)].sort((a, b) => a - b);
  edit.dirty = true;
  const keep = document.activeElement;
  render();
  keep.focus();
};
$("zdel").onclick = () => { edit.positions.splice(sel, 1); sel = null; changed(); };
$("addzone").onclick = () => { edit.positions.push({ label: "?", covers: [], x: 0.5, y: 0.5 }); sel = edit.positions.length - 1; changed(); };
$("zin").onclick = () => { zoom = Math.min(250, zoom + 25); localStorage.setItem("rospisZoom", zoom); render(); };
$("zout").onclick = () => { zoom = Math.max(100, zoom - 25); localStorage.setItem("rospisZoom", zoom); render(); };
$("newbtn").onclick = () => {
  const n = Number($("newsize").value);
  if (!(n >= 2 && n <= 16)) { toast("Размер схемы — от 2 до 16.", true); return; }
  if (base(n) && !confirm("Схема на " + n + " уже есть. Заменить её копией текущей?")) return;
  open(n, edit.size);
};
$("save").onclick = async () => {
  const pr = problems();
  if (pr.errs.length) { toast(pr.errs.join("\n"), true); return; }
  if (!confirm("Сохранить схему на " + edit.size + "? Бот сразу начнёт брать её для новых росписей (утверждённые не меняются).")) return;
  try {
    const r = await api("/api/layouts/save", { size: edit.size, from: edit.from, positions: edit.positions });
    if (!r.saved) { toast(r.errors.join("\n"), true); return; }
    L = r;
    toast("Сохранено. Новые росписи с " + edit.size + " людьми — по этой схеме.");
    open(edit.size);
  } catch (e) { if (e.message !== "login") toast(e.message, true); }
};
$("resetbtn").onclick = async () => {
  if (!confirm("Вернуть схему на " + edit.size + " как в Excel? Правки с сайта для неё пропадут (копия останется на сервере).")) return;
  try { L = await api("/api/layouts/reset", { size: edit.size }); toast("Схема как в Excel."); open(edit.size); }
  catch (e) { if (e.message !== "login") toast(e.message, true); }
};
window.addEventListener("beforeunload", (e) => { if (edit && edit.dirty) { e.preventDefault(); e.returnValue = ""; } });

(async () => {
  try { await loadMe(); L = await api("/api/layouts"); } catch (e) { if (e.message !== "login") toast(e.message, true); return; }
  open(base(size) ? size : (base(10) ? 10 : L.layouts[0].size));
})();
