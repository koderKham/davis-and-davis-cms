document.addEventListener("submit", (e) => {
  const form = e.target;
  if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) { e.preventDefault(); return; }
  if (form.method !== "post") return;
  if (form.dataset.sent) { e.preventDefault(); return; }  // ignore double clicks
  form.dataset.sent = "1";
});
window.addEventListener("pageshow", () => document.querySelectorAll("form[data-sent]").forEach((f) => delete f.dataset.sent));

const area = document.getElementById("area");
if (area) {
  const show = () => document.querySelectorAll("[data-area]").forEach((f) => { f.hidden = f.dataset.area !== area.value; });
  area.addEventListener("change", show);
  show();
}

const menu = document.getElementById("menu");
if (menu) menu.addEventListener("click", () => {
  menu.setAttribute("aria-expanded", String(document.getElementById("nav").classList.toggle("open")));
});

const since = document.querySelector("[data-since]");
if (since) {
  const start = Date.parse(since.dataset.since);
  const tick = () => {
    const s = Math.max(0, Math.floor((Date.now() - start) / 1000));
    since.textContent = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map((n) => String(n).padStart(2, "0")).join(":");
  };
  tick();
  setInterval(tick, 1000);
}
