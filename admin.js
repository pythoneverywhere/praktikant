/* Админ-панель: разделы, таблицы, выдвижные карточки записей, дашборд. Запросы — через Auth._request (auth.js). */
(() => {
  "use strict";

  // ---------- Константы ----------
  const S = {
    AWAITING: "Ожидает оплаты",
    UNPAID: "Не оплачена",
    WAITING: "Ждёт подтверждения",
    REJECTED: "Отклонена",
    ACTIVE: "Активна",
    COMPLETED: "Завершена",
  };
  const STATUSES = [S.WAITING, S.ACTIVE, S.AWAITING, S.COMPLETED, S.REJECTED, S.UNPAID];
  const STATUS_CLASS = {
    [S.AWAITING]: "none", [S.UNPAID]: "none", [S.WAITING]: "pending",
    [S.REJECTED]: "rejected", [S.ACTIVE]: "active", [S.COMPLETED]: "done",
  };
  const W_STATUS = { pending: ["Ожидает", "pending"], approved: ["Выплачено", "active"], rejected: ["Отклонена", "rejected"] };
  const PAY_STATUS = {
    creating: "Создаётся", pending: "Ждёт оплаты", waiting_for_capture: "Ждёт списания", succeeded: "Оплачен",
    canceled: "Отменён", error: "Ошибка", refund_pending: "Возврат в обработке", refunded: "Возвращён",
  };
  const AUDIT = {
    user_updated: "Изменил аккаунт",
    user_deleted: "Удалил аккаунт",
    user_sessions_revoked: "Завершил сессии пользователя",
    user_email_verified: "Подтвердил email",
    user_email_unverified: "Снял подтверждение email",
    application_status_changed: "Сменил статус заявки",
    application_note: "Добавил заметку к заявке",
    withdrawal_request_processed: "Обработал вывод",
    promocode_frozen: "Заморозил промокод",
    promocode_unfrozen: "Разморозил промокод",
    export_applications: "Выгрузил заявки (CSV)",
    export_users: "Выгрузил пользователей (CSV)",
    admin_unlocked: "Вошёл в админ-панель по паролю",
    admin_unlock_failed: "Неверный пароль админ-панели",
  };
  const USER_ACTION = {
    profile_updated: "Обновил профиль",
    password_changed: "Сменил пароль",
    application_created: "Создал заявку",
    referral_code_created: "Создал промокод",
    referral_card_bound: "Заполнил реквизиты СБП",
    referral_withdraw_requested: "Запросил вывод",
    admin_updated_account: "Админ изменил аккаунт",
    admin_revoked_sessions: "Админ завершил все сессии",
  };
  const FIELD_NAMES = { name: "имя", email: "email", phone: "телефон", role: "роль", referralCode: "промокод" };

  // ---------- Утилиты ----------
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v) => `${Number(v || 0).toLocaleString("ru-RU")} ₽`;
  const num = (v) => Number(v || 0).toLocaleString("ru-RU");
  const toDate = (v) => { if (!v) return null; const d = new Date(v); return Number.isNaN(d.getTime()) ? null : d; };
  const fmtDate = (v) => { const d = toDate(v); return d ? d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—"; };
  const fmtDay = (v) => { const d = toDate(v); return d ? d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric" }) : "—"; };
  function ago(v) {
    const d = toDate(v); if (!d) return "—";
    const s = Math.round((Date.now() - d.getTime()) / 1000);
    if (s < 60) return "только что";
    if (s < 3600) return `${Math.floor(s / 60)} мин назад`;
    if (s < 86400) return `${Math.floor(s / 3600)} ч назад`;
    if (s < 86400 * 7) return `${Math.floor(s / 86400)} дн назад`;
    return fmtDay(v);
  }
  // Недавнее — «5 мин назад» + дата; старое — дата + время.
  function whenCell(v) {
    const d = toDate(v); if (!d) return "—";
    const recent = Date.now() - d.getTime() < 86400 * 7 * 1000;
    const time = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    return recent ? `${esc(ago(v))}<span class="sub">${esc(fmtDay(v))}, ${esc(time)}</span>` : `${esc(fmtDay(v))}<span class="sub">${esc(time)}</span>`;
  }
  const initials = (name) => (String(name || "?").trim().split(/\s+/).slice(0, 2).map((p) => p[0]).join("") || "?").toUpperCase();
  const statusPill = (s) => `<span class="status status--${STATUS_CLASS[s] || "none"}">${esc(s || "—")}</span>`;
  const debounce = (fn, ms = 300) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
  const icon = (id) => `<svg><use href="#${id}"/></svg>`;
  const copyBtn = (value) => value ? `<button class="copy" type="button" data-copy="${esc(value)}" title="Скопировать" aria-label="Скопировать">${icon("i-copy")}</button>` : "";
  const phoneFmt = (p) => {
    const d = String(p || "").replace(/\D/g, "");
    return d.length === 11 && d[0] === "7" ? `+7 ${d.slice(1, 4)} ${d.slice(4, 7)}-${d.slice(7, 9)}-${d.slice(9)}` : (p || "—");
  };
  const qs = (obj) => {
    const q = new URLSearchParams();
    Object.entries(obj).forEach(([k, v]) => { if (v !== "" && v !== null && v !== undefined && v !== false) q.set(k, String(v)); });
    const s = q.toString();
    return s ? `?${s}` : "";
  };
  const LOCKED = "Админ-панель заблокирована: введите пароль";
  async function api(url, opts) {
    const res = await Auth._request(url, opts);
    if (!res.ok && res.error === LOCKED) showLock();
    return res;
  }

  function paymentInfo(p) {
    if (!p) return { text: "Нет оплаты", cls: "" };
    if (p.refunded) return { text: `Возврат ${money(p.amount)}`, cls: "tag--warn" };
    if (p.paid) return { text: `Оплачено ${money(p.amount)}`, cls: "tag--ok" };
    if (p.status === "canceled" || p.status === "error") return { text: PAY_STATUS[p.status], cls: "tag--err" };
    return { text: PAY_STATUS[p.status] || p.status, cls: "" };
  }

  // ---------- Тосты и диалог ----------
  function toast(text, type = "ok") {
    if (text === LOCKED) return; // вместо тоста показывается экран пароля
    const el = document.createElement("div");
    el.className = `toast toast--${type}`;
    el.innerHTML = `${icon(type === "ok" ? "i-ok" : "i-warn")}<div>${esc(text)}</div>`;
    $("#toasts").appendChild(el);
    setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 300); }, type === "ok" ? 3200 : 6000);
  }

  function dialog({ title, text = "", ok = "Подтвердить", danger = false, input = null }) {
    return new Promise((resolve) => {
      const bg = $("#modalBg"), okBtn = $("#modalOk"), cancel = $("#modalCancel"), inp = $("#modalInput");
      $("#modalTitle").textContent = title;
      $("#modalText").textContent = text;
      $("#modalText").hidden = !text;
      okBtn.textContent = ok;
      okBtn.className = `btn ${danger ? "btn--danger" : "btn--gold"}`;
      inp.hidden = !input;
      inp.value = "";
      inp.placeholder = input?.placeholder || "";
      bg.classList.add("open");
      (input ? inp : okBtn).focus();
      const done = (result) => {
        bg.classList.remove("open");
        okBtn.onclick = cancel.onclick = bg.onclick = null;
        document.removeEventListener("keydown", onKey, true);
        resolve(result);
      };
      const onKey = (e) => {
        if (e.key === "Escape") { e.stopPropagation(); done(null); }
        if (e.key === "Enter" && (!input || e.ctrlKey || e.metaKey)) { e.preventDefault(); done({ value: inp.value.trim() }); }
      };
      okBtn.onclick = () => done({ value: inp.value.trim() });
      cancel.onclick = () => done(null);
      bg.onclick = (e) => { if (e.target === bg) done(null); };
      document.addEventListener("keydown", onKey, true);
    });
  }

  async function busy(btn, fn) {
    if (!btn) return fn();
    if (btn.disabled) return undefined;
    btn.disabled = true;
    btn.classList.add("is-busy");
    try { return await fn(); } finally { btn.disabled = false; btn.classList.remove("is-busy"); }
  }

  document.addEventListener("click", async (e) => {
    const c = e.target.closest("[data-copy]");
    if (!c) return;
    e.stopPropagation();
    try { await navigator.clipboard.writeText(c.dataset.copy); toast("Скопировано"); } catch (_) { toast("Не удалось скопировать", "err"); }
  });

  // ---------- Таблица с пагинацией ----------
  function createList({ table, foot, url, params, columns, onRow, empty, pageSize = 20, after }) {
    const state = { page: 1, pageSize, rows: [], openKey: null };
    const tableEl = $(table), footEl = $(foot);

    tableEl.innerHTML = `<thead><tr>${columns.map((c) => `<th class="${c.cls || ""}">${esc(c.label)}</th>`).join("")}</tr></thead><tbody></tbody>`;
    const tbody = $("tbody", tableEl);

    let reqId = 0;
    async function load(resetPage = false) {
      if (resetPage) state.page = 1;
      const my = ++reqId;
      if (!state.rows.length) {
        tbody.innerHTML = Array.from({ length: 5 }, () => `<tr class="skeleton">${columns.map(() => "<td><div></div></td>").join("")}</tr>`).join("");
      }
      const res = await api(url() + qs({ ...params(), page: state.page, pageSize: state.pageSize }));
      if (my !== reqId) return null;
      if (!res.ok) { toast(res.error || "Не удалось загрузить данные", "err"); tbody.innerHTML = ""; return null; }
      const { rows, pagination } = after(res);
      state.rows = rows;
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="${columns.length}" style="cursor:default"><div class="empty">${icon("i-empty")}${esc(empty)}</div></td></tr>`;
      } else {
        tbody.innerHTML = rows.map((r, i) => `<tr data-i="${i}" tabindex="0">${columns.map((c) => `<td class="${c.cls || ""}" data-label="${esc(c.label)}"><div class="cv">${c.render(r)}</div></td>`).join("")}</tr>`).join("");
      }
      renderFoot(pagination || {});
      return res;
    }

    function renderFoot(p) {
      const page = p.page || 1, pages = p.totalPages || 1, total = p.total || 0;
      const from = total ? (page - 1) * state.pageSize + 1 : 0, to = Math.min(page * state.pageSize, total);
      footEl.innerHTML = `
        <span>${from}–${to} из ${num(total)}</span>
        <div class="pager">
          <select class="sel" aria-label="Строк на странице">${[10, 20, 50, 100].map((n) => `<option value="${n}" ${n === state.pageSize ? "selected" : ""}>${n} на стр.</option>`).join("")}</select>
          <button class="btn btn--dark btn--sm" type="button" data-p="prev" ${page <= 1 ? "disabled" : ""}>← Назад</button>
          <span class="nowrap">${page} / ${pages}</span>
          <button class="btn btn--dark btn--sm" type="button" data-p="next" ${page >= pages ? "disabled" : ""}>Вперёд →</button>
        </div>`;
      $("select", footEl).onchange = (e) => { state.pageSize = Number(e.target.value); load(true); };
      $$("[data-p]", footEl).forEach((b) => b.onclick = () => {
        state.page += b.dataset.p === "next" ? 1 : -1;
        load();
        tableEl.closest(".table-card").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }

    const pick = (tr) => { if (tr && tr.dataset.i !== undefined) onRow(state.rows[Number(tr.dataset.i)], tr); };
    tbody.addEventListener("click", (e) => { if (!e.target.closest("button, a")) pick(e.target.closest("tr")); });
    tbody.addEventListener("keydown", (e) => { if (e.key === "Enter") pick(e.target.closest("tr")); });

    return { load, state, markOpen: (tr) => { $$("tr.is-open", tbody).forEach((r) => r.classList.remove("is-open")); tr?.classList.add("is-open"); } };
  }

  function bindFilters(ids, reload) {
    const deb = debounce(() => reload(true), 350);
    ids.forEach((id) => {
      const el = $(id);
      el.addEventListener(el.type === "search" ? "input" : "change", el.type === "search" ? deb : () => reload(true));
    });
  }
  function bindChips(container, onPick) {
    $(container).addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;
      $$(".chip", $(container)).forEach((c) => c.classList.toggle("active", c === chip));
      onPick(chip.dataset.v);
    });
  }
  const chipValue = (container) => $(".chip.active", $(container))?.dataset.v ?? "";
  const whoCell = (u) => u && u.name
    ? `<div class="who"><span class="avatar">${esc(initials(u.name))}</span><div><b>${esc(u.name)}</b><span class="sub">${esc(u.email || phoneFmt(u.phone))}</span></div></div>`
    : `<span class="muted">ID ${esc(u?.id ?? "—")}</span>`;

  // ---------- Выдвижная панель ----------
  const drawer = {
    open({ eyebrow, title, meta = "", body = "", foot = "" }) {
      $("#drawerEyebrow").textContent = eyebrow;
      $("#drawerTitle").textContent = title;
      $("#drawerMeta").innerHTML = meta;
      $("#drawerBody").innerHTML = body;
      $("#drawerFoot").innerHTML = foot;
      $("#drawerFoot").hidden = !foot;
      $("#drawerBody").scrollTop = 0;
      if (!document.body.classList.contains("drawer-open")) {
        this.returnFocus = document.activeElement;
        document.body.classList.add("drawer-open");
        $("#drawer").setAttribute("aria-hidden", "false");
        setTimeout(() => $("#drawerClose").focus(), 50);
      }
    },
    loading(eyebrow) { this.open({ eyebrow, title: "Загрузка…", body: '<div class="block skeleton" style="height:180px"></div>' }); },
    close() {
      if (!document.body.classList.contains("drawer-open")) return;
      document.body.classList.remove("drawer-open");
      $("#drawer").setAttribute("aria-hidden", "true");
      $$("tr.is-open").forEach((r) => r.classList.remove("is-open"));
      const [view] = location.hash.slice(1).split("/");
      history.replaceState(null, "", `#${view || "overview"}`);
      this.returnFocus?.focus?.();
    },
    isOpen: () => document.body.classList.contains("drawer-open"),
  };
  $("#drawerClose").onclick = () => drawer.close();
  $("#drawerBg").onclick = () => drawer.close();
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && drawer.isOpen() && !$("#modalBg").classList.contains("open")) drawer.close();
    if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName) && !drawer.isOpen()) {
      const inp = $(".view.active .search input");
      if (inp) { e.preventDefault(); inp.focus(); }
    }
  });
  const setHash = (h) => history.replaceState(null, "", `#${h}`);
  const kv = (pairs) => `<dl class="kv">${pairs.filter(Boolean).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;

  // =========================================================
  // Заявки
  // =========================================================
  let aStatus = "";
  const apps = createList({
    table: "#aTable", foot: "#aFoot", empty: "Заявок по этим условиям нет",
    url: () => "/api/admin/applications",
    params: () => ({ q: $("#aQ").value.trim(), status: aStatus === "payLater" ? S.AWAITING : aStatus, payLater: aStatus === "payLater", tariff: $("#aTariff").value, promo: $("#aPromo").value, sort: $("#aSort").value, dateFrom: $("#aFrom").value, dateTo: $("#aTo").value }),
    after: (res) => { renderAppChips(res.statusCounts || {}); return { rows: res.applications || [], pagination: res.pagination }; },
    columns: [
      { label: "№", cls: "id", render: (a) => `#${a.id}` },
      { label: "Клиент", cls: "primary", render: (a) => whoCell(a.user) },
      { label: "Тариф", render: (a) => `${esc(a.tariff)}<span class="sub">${esc(a.weeks)} нед.${a.promoCode ? ` · <span class="tag tag--gold">${esc(a.promoCode)}</span>` : ""}</span>` },
      { label: "Статус", render: (a) => `${statusPill(a.status)}${a.payLater && a.status === S.AWAITING ? '<span class="sub">оплата отложена</span>' : ""}` },
      { label: "Оплата", render: (a) => { const p = paymentInfo(a.payment); return `<span class="tag ${p.cls}">${esc(p.text)}</span>`; } },
      { label: "Сумма", cls: "num", render: (a) => money(a.totalPrice) },
      { label: "Создана", cls: "nowrap", render: (a) => whenCell(a.createdAt) },
    ],
    onRow: (a, tr) => { apps.markOpen(tr); openApplication(a.id); },
  });

  function renderAppChips(counts) {
    const total = Object.values(counts).reduce((s, n) => s + n, 0);
    const chips = [["", "Все", total], ...STATUSES.map((s) => [s, s, counts[s] || 0]), ["payLater", "Отложена оплата", null]];
    $("#aChips").innerHTML = chips.map(([v, label, n]) => `<button class="chip ${v === aStatus ? "active" : ""}" type="button" data-v="${esc(v)}">${v && v !== "payLater" ? '<span class="dot"></span>' : ""}${esc(label)}${n !== null ? ` <b>${num(n)}</b>` : ""}</button>`).join("");
  }
  bindChips("#aChips", (v) => { aStatus = v; apps.load(true); });
  bindFilters(["#aQ", "#aTariff", "#aPromo", "#aSort", "#aFrom", "#aTo"], apps.load);
  $("#appsExport").onclick = () => {
    const p = { q: $("#aQ").value.trim(), status: aStatus === "payLater" ? S.AWAITING : aStatus, tariff: $("#aTariff").value, promo: $("#aPromo").value, sort: $("#aSort").value, dateFrom: $("#aFrom").value, dateTo: $("#aTo").value };
    location.href = `/api/admin/export/applications.csv${qs(p)}`;
  };

  async function openApplication(id) {
    setHash(`applications/${id}`);
    drawer.loading(`Заявка #${id}`);
    const res = await api(`/api/admin/applications/${id}`);
    if (!res.ok) { drawer.open({ eyebrow: `Заявка #${id}`, title: "Не удалось загрузить", body: `<div class="err-box">${esc(res.error)}</div>` }); return; }
    renderApplication(res.application);
  }

  function renderApplication(a) {
    const u = a.user || {};
    const paid = a.payment?.paid && !a.payment?.refunded;
    const quick = [];
    if (a.status === S.WAITING) {
      quick.push(`<button class="btn btn--gold" data-set="${S.ACTIVE}">Подтвердить — практика активна</button>`);
      quick.push(`<button class="btn btn--danger" data-set="${S.REJECTED}">Отклонить${paid ? " и вернуть деньги" : ""}</button>`);
    } else if (a.status === S.AWAITING) {
      quick.push(`<button class="btn btn--dark" data-set="${S.WAITING}">Оплачено вне сайта</button>`);
      quick.push(`<button class="btn btn--danger" data-set="${S.REJECTED}">Отклонить</button>`);
    } else if (a.status === S.ACTIVE) {
      quick.push(`<button class="btn btn--gold" data-set="${S.COMPLETED}">Завершить практику</button>`);
    }
    const p = paymentInfo(a.payment);
    const body = `
      ${quick.length ? `<div class="block"><h3>Действия</h3><div class="actions-grid">${quick.map((b, i) => i === 0 && quick.length === 1 ? b.replace("btn ", "btn full ") : b).join("")}</div></div>` : ""}
      <div class="block">
        <h3>Клиент <button class="btn btn--dark btn--sm" type="button" data-open-user="${u.id}">Профиль →</button></h3>
        <div class="who" style="margin-bottom:12px"><span class="avatar avatar--lg">${esc(initials(u.name))}</span><div><b style="font-size:16px">${esc(u.name || `ID ${u.id}`)}</b><span class="sub">Аккаунт #${esc(u.id)}${u.emailVerified ? " · email подтверждён" : ""}</span></div></div>
        ${kv([
          ["Email", u.email ? `<a href="mailto:${esc(u.email)}">${esc(u.email)}</a>${copyBtn(u.email)}` : "—"],
          ["Телефон", u.phone ? `<a href="tel:+${esc(String(u.phone).replace(/\D/g, ""))}">${esc(phoneFmt(u.phone))}</a>${copyBtn(u.phone)}` : "—"],
          ["Соцсети", `${esc(a.socials || "—")}${copyBtn(a.socials)}`],
        ])}
      </div>
      <div class="block">
        <h3>Практика</h3>
        ${kv([
          ["Тариф", `${esc(a.tariff)} · ${esc(a.weeks)} нед.`],
          ["Учебное заведение", esc(a.institution || "—")],
          ["Курс / направление", esc([a.course, a.direction].filter(Boolean).join(" · ") || "—")],
          ["Сроки", `${esc(fmtDay(a.practiceStartAt))} — ${esc(fmtDay(a.practiceEndAt))}`],
          ["Создана", esc(fmtDate(a.createdAt))],
          ["Изменена", esc(fmtDate(a.updatedAt))],
        ])}
      </div>
      <div class="block">
        <h3>Расчёт и оплата</h3>
        ${kv([
          ["Цена недели", money(a.weeklyPrice)],
          ["Промокод", a.promoCode ? `<span class="tag tag--gold">${esc(a.promoCode)}</span>${a.referrer ? ` <span class="muted">— ${esc(a.referrer.name)}</span>` : ""}` : "—"],
          ["Скидка", a.promoDiscount ? `−${money(a.promoDiscount)}` : "—"],
          ["Реферу начислится", a.referralReward ? money(a.referralReward) : "—"],
          ["Оплата", `<span class="tag ${p.cls}">${esc(p.text)}</span>${a.payment?.paidAt ? ` <span class="muted">${esc(fmtDate(a.payment.paidAt))}</span>` : ""}`],
        ])}
        <div class="price-total"><span class="muted">Итого</span><b>${money(a.totalPrice)}</b></div>
        ${(a.payments || []).length > 1 ? `<div class="list-compact" style="margin-top:12px">${a.payments.map((x) => `<div class="li static"><span>${esc(PAY_STATUS[x.rawStatus] || x.rawStatus)} · <span class="muted">${esc(fmtDate(x.createdAt))}</span></span><span class="num">${money(x.amount)}</span></div>`).join("")}</div>` : ""}
        ${(a.payments || []).filter((x) => x.error).map((x) => `<div class="err-box" style="margin-top:10px">${esc(x.error)}</div>`).join("")}
      </div>
      <div class="block">
        <h3>Заметки администраторов</h3>
        <div class="notes">${(a.notes || []).length ? a.notes.map((n) => `<div class="note">${esc(n.meta?.text)}<small>${esc(n.admin?.name || "—")} · ${esc(fmtDate(n.createdAt))}</small></div>`).join("") : '<div class="muted" style="font-size:13px">Заметок нет. Клиент их не видит.</div>'}</div>
        <div class="inline-form"><textarea id="noteText" placeholder="Например: созвонились, ждём документы от вуза"></textarea></div>
        <button class="btn btn--dark btn--sm" type="button" id="noteSave" style="margin-top:8px">Добавить заметку</button>
      </div>
      <div class="block">
        <h3>История статусов</h3>
        <div class="timeline">${(a.history || []).length ? a.history.map((h) => `<div class="timeline-item">${esc(fmtDate(h.createdAt))} — ${h.oldStatus ? `${esc(h.oldStatus)} → ` : ""}<b>${esc(h.newStatus)}</b>${h.note ? `<br>${esc(h.note)}` : ""}${h.changedByName ? ` · ${esc(h.changedByName)}` : ""}</div>`).join("") : '<div class="timeline-item">История пуста</div>'}</div>
      </div>
      <div class="block">
        <h3>Сменить статус вручную</h3>
        <div class="inline-form">
          <select class="sel" id="statusSel">${STATUSES.map((s) => `<option ${s === a.status ? "selected" : ""}>${esc(s)}</option>`).join("")}</select>
          <button class="btn btn--dark" type="button" id="statusSave">Сохранить</button>
        </div>
      </div>`;
    drawer.open({
      eyebrow: `Заявка #${a.id}`,
      title: `${a.tariff} · ${money(a.totalPrice)}`,
      meta: `${statusPill(a.status)}${a.payLater && a.status === S.AWAITING ? '<span class="tag">оплата отложена</span>' : ""}<span class="muted" style="font-size:13px">${esc(ago(a.createdAt))}</span>`,
      body,
    });

    const setStatus = async (status, btn) => {
      if (status === a.status) { toast("Статус не изменился"); return; }
      let text = `Статус: «${a.status}» → «${status}». Клиент получит уведомление.`;
      if (status === S.REJECTED && paid) text += `\n\nОплата ${money(a.payment.amount)} будет автоматически возвращена через ЮKassa.`;
      const ok = await dialog({ title: `Сменить статус заявки #${a.id}?`, text, ok: "Сменить", danger: status === S.REJECTED });
      if (!ok) return;
      await busy(btn, async () => {
        const r = await api(`/api/admin/applications/${a.id}/status`, { method: "PATCH", body: { status } });
        if (!r.ok) { toast(r.error, "err"); return; }
        toast(`Заявка #${a.id}: ${status}`);
        refreshAfterChange();
        openApplication(a.id);
      });
    };
    $$("#drawerBody [data-set]").forEach((b) => b.onclick = () => setStatus(b.dataset.set, b));
    $("#statusSave").onclick = (e) => setStatus($("#statusSel").value, e.currentTarget);
    $("#noteSave").onclick = (e) => busy(e.currentTarget, async () => {
      const text = $("#noteText").value.trim();
      if (!text) { $("#noteText").focus(); return; }
      const r = await api(`/api/admin/applications/${a.id}/notes`, { method: "POST", body: { text } });
      if (!r.ok) { toast(r.error, "err"); return; }
      toast("Заметка сохранена");
      openApplication(a.id);
    });
    $("[data-open-user]")?.addEventListener("click", () => openUser(u.id));
  }

  // =========================================================
  // Пользователи
  // =========================================================
  const users = createList({
    table: "#uTable", foot: "#uFoot", empty: "Пользователи не найдены",
    url: () => "/api/admin/users",
    params: () => ({ q: $("#uQ").value.trim(), role: $("#uRole").value, verified: $("#uVerified").value, sort: $("#uSort").value }),
    after: (res) => ({ rows: res.users || [], pagination: res.pagination }),
    columns: [
      { label: "ID", cls: "id", render: (u) => u.id },
      { label: "Пользователь", cls: "primary", render: (u) => whoCell(u) },
      { label: "Телефон", cls: "nowrap", render: (u) => esc(phoneFmt(u.phone)) },
      { label: "Роль", render: (u) => u.role === "admin" ? '<span class="tag tag--gold">Админ</span>' : '<span class="tag">Пользователь</span>' },
      { label: "Email", render: (u) => u.emailVerified ? '<span class="tag tag--ok">Подтверждён</span>' : '<span class="tag tag--warn">Нет</span>' },
      { label: "Промокод", render: (u) => u.referralCode ? `<span class="code">${esc(u.referralCode)}</span>` : '<span class="muted">—</span>' },
      { label: "Заявок", cls: "num", render: (u) => num(u.applicationsCount) },
      { label: "Оплачено", cls: "num", render: (u) => money(u.spent) },
      { label: "Регистрация", cls: "nowrap", render: (u) => esc(fmtDay(u.createdAt)) },
    ],
    onRow: (u, tr) => { users.markOpen(tr); openUser(u.id); },
  });
  bindFilters(["#uQ", "#uRole", "#uVerified", "#uSort"], users.load);
  $("#usersExport").onclick = () => { location.href = `/api/admin/export/users.csv${qs({ q: $("#uQ").value.trim(), role: $("#uRole").value, verified: $("#uVerified").value })}`; };

  async function openUser(id) {
    setHash(`users/${id}`);
    drawer.loading(`Аккаунт #${id}`);
    const [res, actions] = await Promise.all([api(`/api/admin/users/${id}`), api(`/api/admin/users/${id}/actions?limit=50`)]);
    if (!res.ok) { drawer.open({ eyebrow: `Аккаунт #${id}`, title: "Не удалось загрузить", body: `<div class="err-box">${esc(res.error)}</div>` }); return; }
    renderUser(res, actions.ok ? actions.actions || [] : []);
  }

  function actionMeta(m) {
    if (!m || typeof m !== "object") return "";
    const parts = [];
    if (m.tariff) parts.push(m.tariff);
    if (m.weeks) parts.push(`${m.weeks} нед.`);
    if (m.totalPrice) parts.push(money(m.totalPrice));
    if (m.promoCode) parts.push(`промокод ${m.promoCode}`);
    if (m.requestedAmount) parts.push(money(m.requestedAmount));
    if (m.changes && typeof m.changes === "object") parts.push(`изменено: ${Object.keys(m.changes).map((k) => FIELD_NAMES[k] || k).join(", ")}`);
    return parts.join(" · ");
  }

  function renderUser(data, actions) {
    const u = data.user, ref = data.referral || {};
    const isMe = me && me.id === u.id;
    const body = `
      <div class="mini-kv" style="margin-top:0;grid-template-columns:repeat(3,1fr)">
        <div><span>Заявок</span><b>${num(u.applicationsCount)}</b></div>
        <div><span>Оплачено</span><b>${money(u.spent)}</b></div>
        <div><span>Приглашено</span><b>${num(ref.invitedCount)}</b></div>
      </div>
      <div class="block">
        <h3>Профиль</h3>
        <div class="form-grid">
          <label>Имя<input class="inp" id="fName" value="${esc(u.name)}"></label>
          <label>Телефон<input class="inp" id="fPhone" value="${esc(u.phone || "")}"></label>
          <label class="full">Email<input class="inp" id="fEmail" type="email" value="${esc(u.email)}"></label>
          <label>Роль<select class="sel" id="fRole" ${isMe ? "disabled" : ""}><option value="user" ${u.role === "user" ? "selected" : ""}>Пользователь</option><option value="admin" ${u.role === "admin" ? "selected" : ""}>Администратор</option></select></label>
          <label>Промокод<input class="inp code" id="fRef" value="${esc(u.referralCode || "")}" placeholder="нет"></label>
        </div>
        <button class="btn btn--gold" type="button" id="userSave" style="margin-top:12px">Сохранить изменения</button>
      </div>
      <div class="block">
        <h3>Аккаунт</h3>
        ${kv([
          ["ID", `${u.id}`],
          ["Зарегистрирован", esc(fmtDate(u.createdAt))],
          ["Email", u.emailVerified ? '<span class="tag tag--ok">Подтверждён</span>' : '<span class="tag tag--warn">Не подтверждён</span>'],
          ["Реквизиты СБП", u.payoutCard ? `${esc(u.payoutCard.holder)}${u.payoutCard.bank ? `, ${esc(u.payoutCard.bank)}` : ""}<br><span class="muted">${esc(phoneFmt(u.payoutCard.sbpNumber))}</span>` : "—"],
        ])}
        <div class="actions-grid" style="margin-top:12px">
          <button class="btn btn--dark" type="button" id="userVerify">${u.emailVerified ? "Снять подтверждение email" : "Подтвердить email вручную"}</button>
          <button class="btn btn--dark" type="button" id="userLogout" ${isMe ? "disabled" : ""}>Завершить все сессии</button>
        </div>
      </div>
      <div class="block">
        <h3>Заявки</h3>
        <div class="list-compact">${(data.applications || []).length ? data.applications.map((a) => `<div class="li" data-app="${a.id}"><span><span class="muted">#${a.id}</span> ${esc(a.tariff)} · ${esc(a.weeks)} нед. <span class="sub">${esc(fmtDay(a.createdAt))}</span></span><span style="display:grid;justify-items:end;gap:4px">${statusPill(a.status)}<span class="num">${money(a.totalPrice)}</span></span></div>`).join("") : '<div class="muted" style="font-size:13px">Заявок нет</div>'}</div>
      </div>
      <div class="block">
        <h3>Реферальная программа</h3>
        ${kv([
          ["Промокод", u.referralCode ? `<span class="code">${esc(u.referralCode)}</span>` : "—"],
          ["Заморожено", money(ref.frozenAmount)],
          ["Доступно к выводу", money(ref.availableAmount)],
          ["В обработке", money(ref.pendingWithdrawAmount)],
          ["Выплачено", money(ref.withdrawnAmount)],
        ])}
      </div>
      <div class="block">
        <h3>Действия пользователя</h3>
        <div class="timeline">${actions.length ? actions.map((x) => { const d = actionMeta(x.meta); return `<div class="timeline-item">${esc(fmtDate(x.createdAt))} — <b>${esc(USER_ACTION[x.action] || x.action)}</b>${d ? `<br>${esc(d)}` : ""}</div>`; }).join("") : '<div class="timeline-item">Действий пока нет</div>'}</div>
      </div>
      ${isMe ? "" : `<div class="block danger-zone"><h3>Опасная зона</h3><p>Удаление стирает аккаунт, его заявки, платежи из истории и реферальные данные. Отменить нельзя.</p><button class="btn btn--danger" type="button" id="userDelete">Удалить аккаунт</button></div>`}`;
    drawer.open({
      eyebrow: `Аккаунт #${u.id}`,
      title: u.name,
      meta: `${u.role === "admin" ? '<span class="tag tag--gold">Администратор</span>' : '<span class="tag">Пользователь</span>'}<span class="muted" style="font-size:13px">${esc(u.email)}</span>`,
      body,
    });

    $("#userSave").onclick = (e) => busy(e.currentTarget, async () => {
      const payload = { name: $("#fName").value.trim(), email: $("#fEmail").value.trim(), phone: $("#fPhone").value.trim(), role: $("#fRole").value, referralCode: $("#fRef").value.trim() };
      if (payload.role !== u.role) {
        const ok = await dialog({ title: "Сменить роль?", text: payload.role === "admin" ? `${u.name} получит полный доступ к админ-панели.` : `${u.name} потеряет доступ к админ-панели.`, ok: "Сменить роль", danger: payload.role === "admin" });
        if (!ok) return;
      }
      const r = await api(`/api/admin/users/${u.id}`, { method: "PUT", body: payload });
      if (!r.ok) { toast(r.error, "err"); return; }
      toast("Аккаунт сохранён");
      users.load();
      openUser(u.id);
    });
    $("#userVerify").onclick = (e) => busy(e.currentTarget, async () => {
      const r = await api(`/api/admin/users/${u.id}/email-verified`, { method: "PATCH", body: { verified: !u.emailVerified } });
      if (!r.ok) { toast(r.error, "err"); return; }
      toast(u.emailVerified ? "Подтверждение снято" : "Email подтверждён");
      users.load();
      openUser(u.id);
    });
    $("#userLogout").onclick = async (e) => {
      const ok = await dialog({ title: "Завершить все сессии?", text: `${u.name} будет разлогинен на всех устройствах.`, ok: "Завершить" });
      if (!ok) return;
      busy(e.target, async () => {
        const r = await api(`/api/admin/users/${u.id}/logout-all`, { method: "POST" });
        if (!r.ok) { toast(r.error, "err"); return; }
        toast("Сессии завершены");
      });
    };
    $$("#drawerBody [data-app]").forEach((el) => el.onclick = () => openApplication(Number(el.dataset.app)));
    $("#userDelete")?.addEventListener("click", async (e) => {
      const res = await dialog({ title: `Удалить аккаунт #${u.id}?`, text: `Для подтверждения введите email пользователя:\n${u.email}`, ok: "Удалить навсегда", danger: true, input: { placeholder: u.email } });
      if (!res) return;
      if (res.value.toLowerCase() !== String(u.email).toLowerCase()) { toast("Email не совпадает — аккаунт не удалён", "err"); return; }
      busy(e.target, async () => {
        const r = await api(`/api/admin/users/${u.id}`, { method: "DELETE" });
        if (!r.ok) { toast(r.error, "err"); return; }
        toast(`Аккаунт #${u.id} удалён`);
        drawer.close();
        users.load();
        refreshAfterChange();
      });
    });
  }

  // =========================================================
  // Платежи
  // =========================================================
  const payments = createList({
    table: "#pyTable", foot: "#pyFoot", empty: "Платежей нет",
    url: () => "/api/admin/payments",
    params: () => ({ q: $("#pyQ").value.trim(), status: chipValue("#pyChips") }),
    after: (res) => ({ rows: res.payments || [], pagination: res.pagination }),
    columns: [
      { label: "ID", cls: "id", render: (p) => p.id },
      { label: "Клиент", cls: "primary", render: (p) => whoCell(p.user || { id: p.userId }) },
      { label: "Заявка", render: (p) => `<a class="link-gold" href="#applications/${p.applicationId}" data-app="${p.applicationId}">#${p.applicationId}</a>` },
      { label: "Статус", render: (p) => { const cls = p.refunded ? "tag--warn" : p.paid ? "tag--ok" : (p.rawStatus === "canceled" || p.rawStatus === "error") ? "tag--err" : ""; return `<span class="tag ${cls}">${esc(PAY_STATUS[p.rawStatus] || p.rawStatus)}</span>${p.error ? ` <span class="tag tag--err" title="${esc(p.error)}">!</span>` : ""}`; } },
      { label: "Сумма", cls: "num", render: (p) => money(p.amount) },
      { label: "Создан", cls: "nowrap", render: (p) => whenCell(p.createdAt) },
      { label: "Оплачен", cls: "nowrap", render: (p) => p.paidAt ? esc(fmtDate(p.paidAt)) : '<span class="muted">—</span>' },
    ],
    onRow: (p, tr) => { payments.markOpen(tr); openPayment(p); },
  });
  $("#pyTable").addEventListener("click", (e) => { const a = e.target.closest("[data-app]"); if (a) { e.preventDefault(); openApplication(Number(a.dataset.app)); } });
  bindChips("#pyChips", () => payments.load(true));
  bindFilters(["#pyQ"], payments.load);

  function openPayment(p) {
    drawer.open({
      eyebrow: `Платёж #${p.id}`,
      title: money(p.amount),
      meta: `<span class="tag ${p.refunded ? "tag--warn" : p.paid ? "tag--ok" : ""}">${esc(PAY_STATUS[p.rawStatus] || p.rawStatus)}</span>`,
      body: `
        ${p.error ? `<div class="err-box">${esc(p.error)}</div>` : ""}
        <div class="block"><h3>Платёж</h3>${kv([
          ["Заявка", `<a href="#" data-app="${p.applicationId}">#${p.applicationId}</a>`],
          ["Клиент", p.user ? `${esc(p.user.name)}<br><span class="muted">${esc(p.user.email)}</span>` : `ID ${p.userId}`],
          ["Номер заказа", `<span class="code">${esc(p.orderId)}</span>${copyBtn(p.orderId)}`],
          ["ID в ЮKassa", p.providerPaymentId ? `<span class="code">${esc(p.providerPaymentId)}</span>${copyBtn(p.providerPaymentId)}` : "—"],
          ["ID возврата", p.refundId ? `<span class="code">${esc(p.refundId)}</span>${copyBtn(p.refundId)}` : "—"],
          ["Создан", esc(fmtDate(p.createdAt))],
          ["Оплачен", esc(fmtDate(p.paidAt))],
          ["Возвращён", esc(fmtDate(p.refundedAt))],
          ["Обновлён", esc(fmtDate(p.updatedAt))],
        ])}</div>
        <p class="muted" style="font-size:13px;line-height:1.5">Возврат оформляется автоматически при отклонении оплаченной заявки. Если ЮKassa отклонила возврат — оформите его в личном кабинете ЮKassa по ID платежа.</p>`,
    });
    $("#drawerBody [data-app]").onclick = (e) => { e.preventDefault(); openApplication(p.applicationId); };
  }

  // =========================================================
  // Выводы
  // =========================================================
  const withdrawals = createList({
    table: "#wTable", foot: "#wFoot", empty: "Заявок на вывод нет",
    url: () => "/api/admin/withdrawals",
    params: () => ({ q: $("#wQ").value.trim(), status: chipValue("#wChips") }),
    after: (res) => ({ rows: res.withdrawals || [], pagination: res.pagination }),
    columns: [
      { label: "ID", cls: "id", render: (w) => w.id },
      { label: "Пользователь", cls: "primary", render: (w) => whoCell(w.user) },
      { label: "Сумма", cls: "num", render: (w) => `<b>${money(w.amount)}</b>` },
      { label: "СБП", render: (w) => `${esc(phoneFmt(w.sbp.phone))}<span class="sub">${esc([w.sbp.holder, w.sbp.bank].filter(Boolean).join(" · "))}</span>` },
      { label: "Статус", render: (w) => { const [t, c] = W_STATUS[w.status] || [w.status, "none"]; return `<span class="status status--${c}">${esc(t)}</span>`; } },
      { label: "Создана", cls: "nowrap", render: (w) => whenCell(w.createdAt) },
    ],
    onRow: (w, tr) => { withdrawals.markOpen(tr); openWithdrawal(w); },
  });
  bindChips("#wChips", () => withdrawals.load(true));
  bindFilters(["#wQ"], withdrawals.load);

  function openWithdrawal(w) {
    const [t, c] = W_STATUS[w.status] || [w.status, "none"];
    const pending = w.status === "pending";
    drawer.open({
      eyebrow: `Вывод #${w.id}`,
      title: money(w.amount),
      meta: `<span class="status status--${c}">${esc(t)}</span><span class="muted" style="font-size:13px">${esc(ago(w.createdAt))}</span>`,
      body: `
        <div class="block"><h3>Куда переводить (СБП)</h3>${kv([
          ["Телефон", `<b>${esc(phoneFmt(w.sbp.phone))}</b>${copyBtn(String(w.sbp.phone || "").replace(/\D/g, ""))}`],
          ["Получатель", `${esc(w.sbp.holder || "—")}${copyBtn(w.sbp.holder)}`],
          ["Банк", esc(w.sbp.bank || "—")],
          ["Сумма", `<b>${money(w.amount)}</b>${copyBtn(String(w.amount))}`],
        ])}</div>
        <div class="block"><h3>Пользователь <button class="btn btn--dark btn--sm" type="button" data-open-user="${w.user?.id}">Профиль →</button></h3>${kv([
          ["Имя", esc(w.user?.name || "—")],
          ["Email", esc(w.user?.email || "—")],
          ["Промокод", w.user?.referralCode ? `<span class="code">${esc(w.user.referralCode)}</span>` : "—"],
        ])}</div>
        <div class="block"><h3>Обработка</h3>${pending
          ? `<textarea id="wNote" placeholder="Комментарий (увидит пользователь), например: перевод выполнен"></textarea>
             <p class="muted" style="font-size:13px;line-height:1.5;margin-top:8px">Сначала переведите деньги по СБП, затем нажмите «Выплачено».</p>`
          : kv([["Обработана", esc(fmtDate(w.processedAt))], ["Администратор", esc(w.processedBy || "—")], ["Комментарий", esc(w.adminNote || "—")]])}
        </div>`,
      foot: pending ? `<button class="btn btn--danger" type="button" data-w="rejected">Отклонить</button><button class="btn btn--gold" type="button" data-w="approved">Выплачено</button>` : "",
    });
    $("[data-open-user]")?.addEventListener("click", () => w.user?.id && openUser(w.user.id));
    $$("#drawerFoot [data-w]").forEach((b) => b.onclick = async () => {
      const status = b.dataset.w;
      const ok = await dialog({
        title: status === "approved" ? `Подтвердить выплату ${money(w.amount)}?` : "Отклонить вывод?",
        text: status === "approved" ? `Перевод на ${phoneFmt(w.sbp.phone)} (${w.sbp.holder || "—"}) должен быть уже выполнен.` : "Сумма вернётся на баланс пользователя.",
        ok: status === "approved" ? "Выплачено" : "Отклонить",
        danger: status === "rejected",
      });
      if (!ok) return;
      busy(b, async () => {
        const r = await api(`/api/admin/withdrawals/${w.id}/status`, { method: "PATCH", body: { status, adminNote: $("#wNote")?.value.trim() || "" } });
        if (!r.ok) { toast(r.error, "err"); return; }
        toast(status === "approved" ? "Выплата отмечена" : "Вывод отклонён");
        drawer.close();
        withdrawals.load();
        refreshAfterChange();
      });
    });
  }

  // =========================================================
  // Промокоды
  // =========================================================
  const promos = createList({
    table: "#pcTable", foot: "#pcFoot", empty: "Промокодов нет",
    url: () => "/api/admin/promocodes",
    params: () => ({ q: $("#pcQ").value.trim(), frozen: chipValue("#pcChips") }),
    after: (res) => ({ rows: res.promocodes || [], pagination: res.pagination }),
    columns: [
      { label: "Код", render: (p) => `<span class="code" style="font-weight:600">${esc(p.code)}</span>` },
      { label: "Владелец", cls: "primary", render: (p) => whoCell(p.owner) },
      { label: "Статус", render: (p) => p.isFrozen ? '<span class="status status--rejected">Заморожен</span>' : '<span class="status status--active">Активен</span>' },
      { label: "Применений", cls: "num", render: (p) => `${num(p.stats?.uses)}<span class="sub">оплачено ${num(p.stats?.paidUses)}</span>` },
      { label: "Выручка", cls: "num", render: (p) => money(p.stats?.revenue) },
      { label: "Начислено", cls: "num", render: (p) => money(p.stats?.rewards) },
      { label: "Создан", cls: "nowrap", render: (p) => esc(fmtDay(p.createdAt)) },
    ],
    onRow: (p, tr) => { promos.markOpen(tr); openPromo(p); },
  });
  bindChips("#pcChips", () => promos.load(true));
  bindFilters(["#pcQ"], promos.load);

  async function openPromo(p) {
    const st = p.stats || {};
    drawer.open({
      eyebrow: "Промокод",
      title: p.code,
      meta: p.isFrozen ? '<span class="status status--rejected">Заморожен</span>' : '<span class="status status--active">Активен</span>',
      body: `
        <div class="mini-kv" style="margin-top:0;grid-template-columns:repeat(3,1fr)">
          <div><span>Применений</span><b>${num(st.uses)}</b></div>
          <div><span>Выручка</span><b>${money(st.revenue)}</b></div>
          <div><span>Начислено</span><b>${money(st.rewards)}</b></div>
        </div>
        ${p.isFrozen ? `<div class="err-box">Заморожен ${esc(fmtDate(p.frozenAt))}${p.frozenBy ? ` · ${esc(p.frozenBy.name)}` : ""}${p.freezeNote ? `<br>${esc(p.freezeNote)}` : ""}</div>` : ""}
        <div class="block"><h3>Владелец <button class="btn btn--dark btn--sm" type="button" data-open-user="${p.owner?.id}">Профиль →</button></h3>${kv([
          ["Имя", esc(p.owner?.name || "—")], ["Email", esc(p.owner?.email || "—")], ["Телефон", esc(phoneFmt(p.owner?.phone))], ["Создан", esc(fmtDate(p.createdAt))],
        ])}</div>
        <div class="block"><h3>Кто использовал</h3><div class="list-compact" id="promoHistory"><div class="muted" style="font-size:13px">Загрузка…</div></div></div>`,
      foot: p.isFrozen ? '<button class="btn btn--gold" type="button" id="promoToggle">Разморозить</button>' : '<button class="btn btn--danger" type="button" id="promoToggle">Заморозить</button>',
    });
    $("[data-open-user]")?.addEventListener("click", () => p.owner?.id && openUser(p.owner.id));
    $("#promoToggle").onclick = async (e) => {
      const freeze = !p.isFrozen;
      const res = await dialog({ title: freeze ? `Заморозить ${p.code}?` : `Разморозить ${p.code}?`, text: freeze ? "Новые заявки с этим кодом приниматься не будут." : "", ok: freeze ? "Заморозить" : "Разморозить", danger: freeze, input: freeze ? { placeholder: "Причина (необязательно)" } : null });
      if (!res) return;
      busy(e.target, async () => {
        const r = await api(`/api/admin/promocodes/${encodeURIComponent(p.code)}/freeze`, { method: "PATCH", body: { frozen: freeze, note: res.value || "" } });
        if (!r.ok) { toast(r.error, "err"); return; }
        toast(freeze ? "Промокод заморожен" : "Промокод разморожен");
        await promos.load();
        openPromo({ ...r.promocode, stats: st });
      });
    };
    const h = await api(`/api/admin/promocodes/${encodeURIComponent(p.code)}/history?limit=100`);
    const box = $("#promoHistory");
    if (!box) return;
    if (!h.ok) { box.innerHTML = `<div class="err-box">${esc(h.error)}</div>`; return; }
    box.innerHTML = (h.history || []).length
      ? h.history.map((x) => `<div class="li" data-app="${x.applicationId}"><span>${esc(x.usedBy?.name || `ID ${x.usedBy?.id}`)}<span class="sub">#${x.applicationId} · ${esc(x.tariff)} · ${esc(fmtDay(x.createdAt))}</span></span><span style="display:grid;justify-items:end;gap:4px">${statusPill(x.status)}<span class="num">${money(x.totalPrice)}</span></span></div>`).join("")
      : '<div class="muted" style="font-size:13px">Код ещё никто не применял</div>';
    $$("[data-app]", box).forEach((el) => el.onclick = () => openApplication(Number(el.dataset.app)));
  }

  // =========================================================
  // Журнал
  // =========================================================
  function auditDetails(r) {
    const m = r.meta || {};
    const parts = [];
    if (m.newStatus) parts.push(`→ ${m.newStatus}`);
    if (m.text) parts.push(`«${m.text}»`);
    if (m.code) parts.push(m.code);
    if (m.note) parts.push(m.note);
    if (m.oldRole && m.newRole && m.oldRole !== m.newRole) parts.push(`роль: ${m.oldRole} → ${m.newRole}`);
    if (m.oldEmail && m.newEmail && m.oldEmail !== m.newEmail) parts.push(`email: ${m.oldEmail} → ${m.newEmail}`);
    if (m.rows !== undefined) parts.push(`${m.rows} строк`);
    return parts.join(" · ");
  }
  const ENTITY = { admin_session: "Вход", application: "Заявка", user: "Аккаунт", withdrawal_request: "Вывод", promocode: "Промокод", export: "Выгрузка" };
  const audit = createList({
    table: "#lgTable", foot: "#lgFoot", empty: "Записей нет", pageSize: 50,
    url: () => "/api/admin/audit",
    params: () => ({ q: $("#lgQ").value.trim(), entity: $("#lgEntity").value }),
    after: (res) => ({ rows: res.items || [], pagination: res.pagination }),
    columns: [
      { label: "Когда", cls: "nowrap", render: (r) => whenCell(r.createdAt) },
      { label: "Администратор", cls: "primary", render: (r) => r.admin ? whoCell(r.admin) : '<span class="muted">удалён</span>' },
      { label: "Действие", render: (r) => `${esc(AUDIT[r.action] || r.action)}<span class="sub">${esc(auditDetails(r))}</span>` },
      { label: "Запись", cls: "nowrap", render: (r) => r.entityId ? `${esc(ENTITY[r.entityType] || r.entityType)} #${r.entityId}` : esc(ENTITY[r.entityType] || r.entityType) },
    ],
    onRow: (r) => {
      if (r.entityType === "application" && r.entityId) openApplication(r.entityId);
      else if (r.entityType === "user" && r.entityId && r.action !== "user_deleted") openUser(r.entityId);
    },
  });
  bindFilters(["#lgQ", "#lgEntity"], audit.load);

  // =========================================================
  // Обзор
  // =========================================================
  let period = 30, metric = "revenue", stats = null;

  function delta(cur, prev) {
    if (prev === null || prev === undefined) return "";
    if (!prev && !cur) return '<span class="delta delta--flat">0%</span>';
    if (!prev) return '<span class="delta delta--up">новое</span>';
    const d = Math.round(((cur - prev) / prev) * 100);
    const cls = d > 0 ? "up" : d < 0 ? "down" : "flat";
    return `<span class="delta delta--${cls}">${d > 0 ? "+" : ""}${d}%</span>`;
  }

  async function loadStats() {
    const res = await api(`/api/admin/stats?period=${period}`);
    if (!res.ok) { toast(res.error || "Не удалось загрузить статистику", "err"); return; }
    stats = res;
    updateCounters(res.attention);
    renderOverview();
  }

  function updateCounters(att) {
    const set = (id, n) => { const el = $(id); el.textContent = n ? (n > 99 ? "99+" : String(n)) : ""; };
    set("#cntApps", att.waiting + att.payLater);
    set("#cntWithdrawals", att.withdrawals);
    set("#cntPayments", att.paymentErrors);
  }

  function renderOverview() {
    const s = stats, a = s.attention;
    const per = period ? `за ${period} дн.` : "за всё время";
    $("#ovUpdated").textContent = `Обновлено ${new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" })} · данные ${per}`;
    const att = [
      ["Ждут подтверждения", a.waiting, "оплачены, нужен ответ", a.waiting ? "hot" : "", () => gotoApps(S.WAITING)],
      ["Отложенная оплата", a.payLater, "клиент оплатит позже", "", () => gotoApps("payLater")],
      ["Выводы к выплате", a.withdrawals, a.withdrawals ? money(a.withdrawalsAmount) : "нет заявок", a.withdrawals ? "hot" : "", () => go("withdrawals")],
      ["Проблемы с оплатой", a.paymentErrors, "возврат не прошёл", a.paymentErrors ? "bad" : "", () => { $$("#pyChips .chip").forEach((c) => c.classList.toggle("active", c.dataset.v === "problem")); go("payments"); payments.load(true); }],
      ["Скоро завершатся", a.endingSoon, `из ${num(a.active)} активных, ≤ 3 дн.`, "", () => gotoApps(S.ACTIVE)],
    ];
    $("#attention").innerHTML = att.map(([l, n, sub, cls], i) => `<button class="att ${cls}" type="button" data-att="${i}"><span>${esc(l)}</span><b>${num(n)}</b><small>${esc(sub)}</small></button>`).join("");
    $$("#attention [data-att]").forEach((b) => b.onclick = att[Number(b.dataset.att)][4]);

    const kpis = [
      ["i-ruble", "Выручка ЮKassa", money(s.revenue), delta(s.revenue, s.prevRevenue), `${num(s.paidCount)} оплат${s.refunds ? ` · возвраты ${money(s.refunds)}` : ""}`],
      ["i-doc", "Новые заявки", num(s.applications), delta(s.applications, s.prevApplications), `сумма оплаченных ${money(s.ordersAmount)}`],
      ["i-users", "Регистрации", num(s.users), delta(s.users, s.prevUsers), `всего ${num(s.totalUsers)} аккаунтов`],
      ["i-card", "Средний чек", money(s.avgCheck), "", `конверсия в оплату ${String(s.conversion).replace(".", ",")}%`],
    ];
    $("#kpis").innerHTML = kpis.map(([ic, l, v, d, foot]) => `<div class="kpi"><div class="kpi-label">${icon(ic)}${esc(l)}</div><div class="kpi-value">${v}</div><div class="kpi-foot">${d}${d ? "<span>к прошлому периоду</span>" : `<span>${esc(foot)}</span>`}</div>${d ? `<div class="kpi-foot" style="margin-top:4px"><span>${esc(foot)}</span></div>` : ""}</div>`).join("");

    const total = Object.values(s.byStatus).reduce((x, y) => x + y, 0);
    $("#statusList").innerHTML = STATUSES.map((st) => `<button class="status-row" type="button" data-st="${esc(st)}">${statusPill(st)}<b>${num(s.byStatus[st] || 0)}</b></button>`).join("");
    $$("#statusList [data-st]").forEach((b) => b.onclick = () => gotoApps(b.dataset.st));
    $("#miniKv").innerHTML = `<div><span>Всего заявок</span><b>${num(total)}</b></div><div><span>Применений промокодов</span><b>${num(s.promoUses)}</b></div>`;

    $("#tariffSub").textContent = per;
    const maxT = Math.max(1, ...s.byTariff.map((t) => t.count));
    $("#tariffBars").innerHTML = s.byTariff.length
      ? s.byTariff.map((t) => `<div class="hbar-row"><div class="hbar-top"><span>${esc(t.tariff)}</span><span>${num(t.count)} · ${money(t.revenue)}</span></div><div class="hbar-track"><div class="hbar-fill" style="width:${(t.count / maxT) * 100}%"></div></div></div>`).join("")
      : '<div class="muted" style="font-size:14px">За период заявок нет</div>';

    renderChart();
  }

  async function loadRecentWaiting() {
    const r = await api(`/api/admin/applications${qs({ status: S.WAITING, sort: "old", pageSize: 6 })}`);
    const box = $("#recentWaiting");
    if (!r.ok) { box.innerHTML = `<div class="err-box">${esc(r.error)}</div>`; return; }
    const rows = r.applications || [];
    box.innerHTML = rows.length
      ? rows.map((a) => `<div class="recent-row" data-app="${a.id}"><span class="avatar">${esc(initials(a.user?.name))}</span><div style="min-width:0"><div style="font-size:14px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.user?.name || "—")}</div><span class="sub muted" style="font-size:12px">#${a.id} · ${esc(a.tariff)} · ${esc(ago(a.createdAt))}</span></div><span class="num" style="font-size:14px;font-variant-numeric:tabular-nums">${money(a.totalPrice)}</span></div>`).join("")
      : `<div class="empty" style="padding:28px 8px">${icon("i-ok")}Все заявки обработаны</div>`;
    $$("[data-app]", box).forEach((el) => el.onclick = () => openApplication(Number(el.dataset.app)));
  }

  const METRICS = {
    revenue: { title: "Выручка по дням", sub: "Оплаты через ЮKassa за вычетом возвратов", fmt: money, axis: (v) => v >= 1000 ? `${String(Math.round(v / 100) / 10).replace(".", ",")}к` : String(v) },
    applications: { title: "Новые заявки по дням", sub: "Все созданные заявки, включая неоплаченные", fmt: num, axis: String },
    users: { title: "Регистрации по дням", sub: "Новые аккаунты", fmt: num, axis: String },
  };

  function niceMax(v) {
    if (v <= 4) return 4;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  function renderChart() {
    if (!stats) return;
    const m = METRICS[metric];
    $("#chartTitle").textContent = m.title;
    $("#chartSub").textContent = m.sub + (period === 0 ? " · последние 90 дней" : "");
    const data = stats.series.map((d) => ({ date: d.date, v: d[metric] }));
    const box = $("#chart");
    const W = Math.max(280, box.clientWidth || 600), H = 220, L = 40, R = 8, T = 10, B = 24;
    const max = niceMax(Math.max(0, ...data.map((d) => d.v)));
    const iw = W - L - R, ih = H - T - B, band = iw / data.length;
    const bw = Math.max(2, Math.min(18, band - 2));
    const y = (v) => T + ih - (v / max) * ih;
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => max * f);
    const labelEvery = Math.ceil(data.length / Math.max(2, Math.floor(iw / 64)));
    const dLabel = (s) => { const [, mo, da] = s.split("-"); return `${da}.${mo}`; };
    const bar = (x, v) => {
      const h = (v / max) * ih; if (h <= 0) return "";
      const r = Math.min(4, bw / 2, h), top = T + ih - h;
      return `M${x},${T + ih}V${top + r}Q${x},${top} ${x + r},${top}H${x + bw - r}Q${x + bw},${top} ${x + bw},${top + r}V${T + ih}Z`;
    };
    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(m.title)}">
        <g class="grid">${ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}"/>`).join("")}</g>
        <g class="axis">${ticks.map((t) => `<text x="${L - 8}" y="${y(t) + 4}" text-anchor="end">${esc(m.axis(t))}</text>`).join("")}
          ${data.map((d, i) => (i % labelEvery === 0 ? `<text x="${L + band * i + band / 2}" y="${H - 6}" text-anchor="middle">${dLabel(d.date)}</text>` : "")).join("")}</g>
        <g class="bars">${data.map((d, i) => { const x = L + band * i + (band - bw) / 2; return `<rect class="hit" data-i="${i}" x="${L + band * i}" y="${T}" width="${band}" height="${ih}"/><path class="bar" d="${bar(x, d.v)}"/>`; }).join("")}</g>
      </svg>
      <div class="chart-tip" id="chartTip"></div>`;
    const tip = $("#chartTip");
    $$(".hit", box).forEach((h) => {
      h.addEventListener("mouseenter", () => {
        const d = data[Number(h.dataset.i)];
        const scale = box.clientWidth / W;
        tip.innerHTML = `${esc(fmtDay(d.date))}<br><b>${esc(m.fmt(d.v))}</b>`;
        tip.style.left = `${(L + band * Number(h.dataset.i) + band / 2) * scale}px`;
        tip.style.top = `${(y(d.v) - 8) * scale}px`;
        tip.style.opacity = "1";
      });
      h.addEventListener("mouseleave", () => { tip.style.opacity = "0"; });
    });
    $("#chartTable").innerHTML = `<table><thead><tr><th>Дата</th><th>${esc(m.title.replace(" по дням", ""))}</th></tr></thead><tbody>${data.slice().reverse().map((d) => `<tr><td>${esc(fmtDay(d.date))}</td><td>${esc(m.fmt(d.v))}</td></tr>`).join("")}</tbody></table>`;
  }

  $$(".period .seg-btn").forEach((b) => b.onclick = () => {
    $$(".period .seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    period = Number(b.dataset.period);
    loadStats();
  });
  $$("[data-metric]").forEach((b) => b.onclick = () => {
    $$("[data-metric]").forEach((x) => x.classList.toggle("active", x === b));
    metric = b.dataset.metric;
    renderChart();
  });
  $("#chartTableBtn").onclick = (e) => {
    const on = $("#chartCard").classList.toggle("show-table");
    e.currentTarget.textContent = on ? "График" : "Таблица";
  };
  $("#ovRefresh").onclick = (e) => busy(e.currentTarget, () => Promise.all([loadStats(), loadRecentWaiting()]));
  window.addEventListener("resize", debounce(renderChart, 150));
  $("[data-goto-status]").onclick = (e) => { e.preventDefault(); gotoApps(e.currentTarget.dataset.gotoStatus); };

  // =========================================================
  // Навигация
  // =========================================================
  const VIEWS = {
    overview: () => Promise.all([loadStats(), loadRecentWaiting()]),
    applications: () => apps.load(),
    users: () => users.load(),
    payments: () => payments.load(),
    withdrawals: () => withdrawals.load(),
    promocodes: () => promos.load(),
    audit: () => audit.load(),
  };
  const loaded = new Set();
  let current = null;

  function go(view, { reload = false } = {}) {
    if (!VIEWS[view]) view = "overview";
    if (current !== view) {
      $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
      $$(".side-link").forEach((l) => l.classList.toggle("active", l.dataset.view === view));
      $(`.side-link[data-view="${view}"]`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
      current = view;
      if (!location.hash.startsWith(`#${view}`)) setHash(view);
    }
    if (reload || !loaded.has(view)) { loaded.add(view); VIEWS[view](); }
  }
  function gotoApps(status) {
    aStatus = status;
    go("applications");
    apps.load(true);
  }
  function refreshAfterChange() {
    loadStats();
    loaded.forEach((v) => { if (v !== current && v !== "overview") loaded.delete(v); });
    if (current === "applications") apps.load();
    if (current === "overview") loadRecentWaiting();
    if (current === "payments") payments.load();
  }

  function route() {
    const [view, id] = location.hash.slice(1).split("/");
    go(view || "overview");
    if (id && /^\d+$/.test(id)) {
      if (view === "applications") openApplication(Number(id));
      else if (view === "users") openUser(Number(id));
    }
  }
  $$(".side-link").forEach((l) => l.addEventListener("click", (e) => {
    e.preventDefault();
    drawer.close();
    go(l.dataset.view, { reload: current === l.dataset.view });
  }));
  window.addEventListener("hashchange", route);

  document.addEventListener("notifications:new", () => {
    loadStats();
    if (current === "applications") apps.load();
    if (current === "overview") loadRecentWaiting();
  });
  // Счётчики в меню обновляются и без уведомлений — раз в 2 минуты, если вкладка видима.
  setInterval(() => { if (!document.hidden) loadStats(); }, 120000);

  $("#logoutBtn").addEventListener("click", async (e) => {
    e.preventDefault();
    await Auth.logout();
    location.href = "index.html";
  });

  // ---------- Пароль админ-панели ----------
  let started = false;
  function showLock() {
    if (!$("#lockScreen").hidden) return;
    drawer.close();
    document.body.classList.add("locked");
    $("#lockScreen").hidden = false;
    $("#lockErr").hidden = true;
    $("#lockPass").value = "";
    setTimeout(() => $("#lockPass").focus(), 50);
  }
  function hideLock() {
    $("#lockScreen").hidden = true;
    document.body.classList.remove("locked");
  }
  $("#lockForm").addEventListener("submit", (e) => {
    e.preventDefault();
    busy($("#lockSubmit"), async () => {
      const r = await Auth._request("/api/admin/unlock", { method: "POST", body: { password: $("#lockPass").value } });
      if (!r.ok) {
        $("#lockErr").textContent = r.error || "Не удалось проверить пароль";
        $("#lockErr").hidden = false;
        $("#lockPass").select();
        const card = $(".lock-card");
        card.classList.remove("shake"); void card.offsetWidth; card.classList.add("shake");
        return;
      }
      hideLock();
      if (!started) { start(); return; }
      loaded.clear();
      go(current || "overview", { reload: true });
      if (current !== "overview") loadStats();
    });
  });
  $("#lockBtn").onclick = async () => {
    await Auth._request("/api/admin/lock", { method: "POST" });
    showLock();
  };

  function start() {
    started = true;
    route();
    if (current !== "overview") loadStats();
  }

  let me = null;
  (async () => {
    me = await Auth.currentUser();
    if (!me) { location.href = "login.html"; return; }
    if (me.role !== "admin") { location.href = "cabinet.html"; return; }
    $("#sideMe").innerHTML = `<b>${esc(me.name)}</b>${esc(me.email)}`;
    const sess = await Auth._request("/api/admin/session");
    if (sess.ok && sess.required) $("#lockBtn").hidden = false;
    if (sess.ok && sess.required && !sess.unlocked) { showLock(); return; }
    start();
  })();
})();
