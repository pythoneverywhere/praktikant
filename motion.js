/* Анимации интерфейса: появление при прокрутке, волна на кнопках,
   тень шапки, счётчики. Подключать с defer. */
(function () {
  var root = document.documentElement;
  var reduced = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  /* ---------- Появление блоков при прокрутке ---------- */
  var REVEAL =
    "[data-reveal], .hero-text, .hero-card, .section .eyebrow, .section .title, .section .subtitle," +
    ".about-wrap, .about-feature, .compare-wrap, .step, .faq-item, .contact," +
    ".auth-card, body > .card, .wrap > h1, .stat, .sub-card, .ref-card";

  function setupReveal() {
    if (reduced || !("IntersectionObserver" in window)) return;
    var els = Array.prototype.slice.call(document.querySelectorAll(REVEAL));
    if (!els.length) return;

    // Соседние элементы появляются «лесенкой».
    var groupIndex = new Map();
    els.forEach(function (el) {
      var i = groupIndex.get(el.parentElement) || 0;
      groupIndex.set(el.parentElement, i + 1);
      el.style.setProperty("--mo-delay", Math.min(i, 6) * 80 + "ms");
      el.classList.add("mo-reveal");
    });
    root.classList.add("motion-ready");

    var io = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          var el = entry.target;
          io.unobserve(el);
          el.classList.add("mo-in");
          // После появления убираем служебные классы, чтобы вернуть элементу его собственные переходы.
          var delay = parseFloat(el.style.getPropertyValue("--mo-delay")) || 0;
          setTimeout(function () {
            el.classList.remove("mo-reveal", "mo-in");
            el.style.removeProperty("--mo-delay");
          }, delay + 1000);
        });
      },
      { threshold: document.querySelector(".docs-stack") ? 0 : 0.12, rootMargin: "0px 0px -6% 0px" }
    );
    els.forEach(function (el) {
      io.observe(el);
    });
  }

  /* ---------- Волна от точки нажатия ---------- */
  var RIPPLE =
    ".btn, .nav-cta, .tariff-pill, .compare-tab, .tab, .tab-btn, .download-btn," +
    "button.primary, button.danger, button[type='submit'], body > .card > button";

  function setupRipple() {
    if (reduced) return;
    document.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      var host = e.target.closest && e.target.closest(RIPPLE);
      if (!host || host.disabled) return;
      if (!host.classList.contains("mo-ripple-host")) {
        host.classList.add("mo-ripple-host");
        if (getComputedStyle(host).position === "static") host.classList.add("mo-ripple-static");
      }
      var r = host.getBoundingClientRect();
      var size = Math.hypot(r.width, r.height) * 2;
      var dot = document.createElement("span");
      dot.className = "mo-ripple";
      dot.style.width = dot.style.height = size + "px";
      dot.style.left = e.clientX - r.left - size / 2 + "px";
      dot.style.top = e.clientY - r.top - size / 2 + "px";
      host.appendChild(dot);
      dot.addEventListener("animationend", function () {
        dot.remove();
      });
    });
  }

  /* ---------- Тень у шапки при прокрутке ---------- */
  function setupHeader() {
    var header = document.querySelector("header");
    if (!header) return;
    var ticking = false;
    function update() {
      header.classList.toggle("mo-scrolled", window.scrollY > 4);
      ticking = false;
    }
    window.addEventListener(
      "scroll",
      function () {
        if (!ticking) {
          ticking = true;
          requestAnimationFrame(update);
        }
      },
      { passive: true }
    );
    update();
  }

  /* ---------- Счётчики вида «100%» ---------- */
  function setupCounters() {
    if (reduced || !("IntersectionObserver" in window)) return;
    var nums = Array.prototype.filter.call(document.querySelectorAll(".meta-card b"), function (el) {
      return /^\d{1,6}%?$/.test(el.textContent.trim());
    });
    if (!nums.length) return;
    var io = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          io.unobserve(entry.target);
          countUp(entry.target);
        });
      },
      { threshold: 0.6 }
    );
    nums.forEach(function (el) {
      io.observe(el);
    });
  }

  function countUp(el) {
    var text = el.textContent.trim();
    var target = parseInt(text, 10);
    var suffix = text.replace(/^\d+/, "");
    if (!target) return;
    var start = performance.now();
    var dur = 1100;
    (function frame(now) {
      var t = Math.min(1, (now - start) / dur);
      var eased = 1 - Math.pow(1 - t, 3);
      el.textContent = t < 1 ? Math.round(target * eased) + suffix : text;
      if (t < 1) requestAnimationFrame(frame);
    })(start);
  }

  // Плашка перемещается независимо от размеров и положения кнопок.
  function setupSegments() {
    document.querySelectorAll(".seg").forEach(function (group) {
      var buttons = group.querySelectorAll(".seg-btn");
      if (!buttons.length) return;
      var links = group.classList.contains("doc-links");
      var hovered = null;
      function update() {
        var selected = links
          ? group.querySelector(".seg-btn:focus-visible") || buttons[0]
          : group.querySelector(".seg-btn.active");
        var active = hovered || selected;
        if (!active || !active.offsetWidth) return;
        group.style.setProperty("--seg-left", active.offsetLeft + "px");
        group.style.setProperty("--seg-top", active.offsetTop + "px");
        group.style.setProperty("--seg-width", active.offsetWidth + "px");
        group.style.setProperty("--seg-height", active.offsetHeight + "px");
        group.classList.add("sliding");
        if (links) buttons.forEach(function (button) {
          button.classList.toggle("active", button === active);
        });
      }
      if (links) {
        buttons.forEach(function (button) {
          button.addEventListener("pointerenter", function (event) {
            if (event.pointerType === "touch") return;
            hovered = button;
            update();
          });
        });
        group.addEventListener("pointerleave", function () {
          hovered = null;
          update();
        });
        group.addEventListener("focusin", update);
        group.addEventListener("focusout", update);
      } else {
        var observer = new MutationObserver(update);
        buttons.forEach(function (button) {
          observer.observe(button, { attributes: true, attributeFilter: ["class"] });
        });
      }
      if ("ResizeObserver" in window) {
        var resize = new ResizeObserver(update);
        buttons.forEach(function (button) { resize.observe(button); });
      }
      update();
    });
  }

  function init() {
    setupSegments();
    setupReveal();
    setupRipple();
    setupHeader();
    setupCounters();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
