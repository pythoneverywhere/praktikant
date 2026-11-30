/* Переключение тёмной / светлой темы.
   Подключать в <head> БЕЗ defer, чтобы тема применялась до отрисовки (без мигания). */
(function () {
  var KEY = "praktika_theme";
  var root = document.documentElement;

  var SUN =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
  var MOON =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg>';

  var systemQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;

  function systemTheme() {
    return systemQuery && systemQuery.matches ? "light" : "dark";
  }

  function readSaved() {
    try {
      return localStorage.getItem(KEY);
    } catch (_) {
      return null;
    }
  }

  function current() {
    return root.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function apply(theme) {
    root.setAttribute("data-theme", theme);
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "light" ? "#f6f4ef" : "#0d0c0a");
  }

  function updateButtons() {
    var isLight = current() === "light";
    var label = isLight ? "Включить тёмную тему" : "Включить светлую тему";
    document.querySelectorAll(".theme-toggle").forEach(function (btn) {
      btn.innerHTML = isLight ? MOON : SUN;
      btn.setAttribute("aria-label", label);
      btn.setAttribute("title", label);
    });
  }

  function reducedMotion() {
    return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  }

  function spinIcons() {
    document.querySelectorAll(".theme-toggle").forEach(function (btn) {
      btn.classList.remove("is-switching");
      void btn.offsetWidth; // перезапуск анимации
      btn.classList.add("is-switching");
    });
  }

  function switchTo(next) {
    apply(next);
    try {
      // Совпадает с темой устройства — снова следуем за системой.
      if (next === systemTheme()) localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, next);
    } catch (_) {}
    updateButtons();
    spinIcons();
  }

  // Точка, из которой «расходится» новая тема: центр нажатой кнопки или курсор.
  function originOf(evt) {
    var el = evt && evt.currentTarget;
    if (el && el.getBoundingClientRect) {
      var r = el.getBoundingClientRect();
      if (r.width || r.height) return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
    }
    if (evt && typeof evt.clientX === "number" && (evt.clientX || evt.clientY)) {
      return { x: evt.clientX, y: evt.clientY };
    }
    return { x: window.innerWidth - 36, y: 36 };
  }

  var busy = false;

  function toggle(evt) {
    var next = current() === "light" ? "dark" : "light";

    if (reducedMotion() || busy) {
      switchTo(next);
      return;
    }

    // Современные браузеры: круговое «раскрытие» новой темы от кнопки.
    // Координаты передаются через CSS-переменные, а сама анимация задана в CSS,
    // поэтому новый снимок с первого кадра скрыт под кругом нулевого радиуса (без мигания).
    if (typeof document.startViewTransition === "function") {
      var o = originOf(evt);
      var radius = Math.hypot(
        Math.max(o.x, window.innerWidth - o.x),
        Math.max(o.y, window.innerHeight - o.y)
      );
      busy = true;
      root.style.setProperty("--vt-x", o.x + "px");
      root.style.setProperty("--vt-y", o.y + "px");
      root.style.setProperty("--vt-r", Math.ceil(radius) + "px");
      root.classList.add("theme-vt");
      var vt = document.startViewTransition(function () {
        switchTo(next);
      });
      vt.finished
        .catch(function () {})
        .then(function () {
          root.classList.remove("theme-vt");
          busy = false;
        });
      return;
    }

    // Запасной вариант: плавное перетекание цветов.
    busy = true;
    root.classList.add("theme-fade");
    switchTo(next);
    setTimeout(function () {
      root.classList.remove("theme-fade");
      busy = false;
    }, 420);
  }

  function initialTheme() {
    var saved = readSaved();
    return saved === "light" || saved === "dark" ? saved : systemTheme();
  }

  apply(initialTheme());

  // Пока пользователь не выбрал тему сам — следуем за настройкой устройства.
  if (systemQuery) {
    var onSystemChange = function () {
      if (readSaved()) return;
      apply(systemTheme());
      updateButtons();
    };
    if (systemQuery.addEventListener) systemQuery.addEventListener("change", onSystemChange);
    else if (systemQuery.addListener) systemQuery.addListener(onSystemChange);
  }

  function init() {
    var buttons = document.querySelectorAll(".theme-toggle");
    if (!buttons.length) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "theme-toggle theme-toggle--float";
      document.body.appendChild(btn);
      buttons = [btn];
    }
    Array.prototype.forEach.call(buttons, function (btn) {
      btn.addEventListener("click", toggle);
    });
    updateButtons();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.Theme = { toggle: toggle, get: current };
})();
