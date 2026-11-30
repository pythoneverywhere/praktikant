/* Колокольчик уведомлений: вставляется в шапку рядом с переключателем темы. */
(function () {
  const POLL_MS = 60000;
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>';

  async function api(url, method) {
    const res = await fetch(url, { method: method || "GET", credentials: "include", headers: { "Content-Type": "application/json" } });
    if (!res.ok) throw new Error(String(res.status));
    return res.json();
  }

  function fmtTime(raw) {
    if (!raw) return "";
    const d = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(raw) ? raw : raw + "Z");
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function init() {
    const host = document.querySelector("header .header-actions, header .actions");
    if (!host || document.querySelector(".notif")) return;

    const root = document.createElement("div");
    root.className = "notif";
    root.innerHTML =
      '<button class="notif-btn" type="button" aria-label="Уведомления" aria-haspopup="true" aria-expanded="false">' + ICON +
      '<span class="notif-badge" hidden>0</span></button>' +
      '<div class="notif-panel" hidden role="dialog" aria-label="Уведомления">' +
      '<div class="notif-head"><span>Уведомления</span><button class="notif-readall" type="button">Прочитать все</button></div>' +
      '<div class="notif-list"><div class="notif-empty">Загрузка…</div></div></div>';
    const toggle = host.querySelector(".theme-toggle");
    host.insertBefore(root, toggle ? toggle.nextSibling : host.firstChild);

    const btn = root.querySelector(".notif-btn");
    const badge = root.querySelector(".notif-badge");
    const panel = root.querySelector(".notif-panel");
    const list = root.querySelector(".notif-list");
    const readAll = root.querySelector(".notif-readall");
    let stopped = false;

    function setBadge(n) {
      n = Number(n) || 0;
      badge.hidden = n <= 0;
      badge.textContent = n > 99 ? "99+" : String(n);
      readAll.hidden = n <= 0;
    }

    function render(items) {
      list.textContent = "";
      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "notif-empty";
        empty.textContent = "Уведомлений пока нет";
        list.appendChild(empty);
        return;
      }
      items.forEach((n) => {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "notif-item" + (n.isRead ? "" : " is-unread");
        const t = document.createElement("div"); t.className = "notif-title"; t.textContent = n.title;
        const b = document.createElement("div"); b.className = "notif-body"; b.textContent = n.body || "";
        const tm = document.createElement("div"); tm.className = "notif-time"; tm.textContent = fmtTime(n.createdAt);
        item.append(t, b, tm);
        item.addEventListener("click", async () => {
          if (!n.isRead) {
            try {
              const r = await api("/api/notifications/" + n.id + "/read", "POST");
              n.isRead = true; item.classList.remove("is-unread"); setBadge(r.unread);
            } catch (_) { /* ignore */ }
          }
          const here = location.pathname.replace(/^\//, "") || "index.html";
          if (n.link && n.link !== here) location.href = n.link;
        });
        list.appendChild(item);
      });
    }

    async function load() {
      try {
        const data = await api("/api/notifications?limit=30");
        setBadge(data.unread);
        render(data.notifications || []);
      } catch (e) {
        if (e.message === "401") { stopped = true; root.remove(); return; }
        list.innerHTML = '<div class="notif-empty">Не удалось загрузить уведомления</div>';
      }
    }

    async function poll() {
      if (stopped || document.hidden) return;
      try {
        const data = await api("/api/notifications/unread-count");
        const prev = badge.hidden ? 0 : Number(badge.textContent) || 0;
        setBadge(data.unread);
        if (!panel.hidden && data.unread !== prev) load();
        if (data.unread > prev) document.dispatchEvent(new CustomEvent("notifications:new"));
      } catch (e) {
        if (e.message === "401") { stopped = true; root.remove(); }
      }
    }

    function close() { panel.hidden = true; btn.setAttribute("aria-expanded", "false"); }

    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = panel.hidden;
      panel.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      if (open) load();
    });
    readAll.addEventListener("click", async (e) => {
      e.stopPropagation();
      try { await api("/api/notifications/read-all", "POST"); } catch (_) { return; }
      setBadge(0);
      list.querySelectorAll(".is-unread").forEach((el) => el.classList.remove("is-unread"));
    });
    document.addEventListener("click", (e) => { if (!root.contains(e.target)) close(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    document.addEventListener("visibilitychange", poll);

    poll();
    setInterval(poll, POLL_MS);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
