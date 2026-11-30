// Small animations that make the app feel responsive. Safe to remove: the app works without it.
(function () {
  var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  // 1. Ripple on buttons
  document.addEventListener("pointerdown", function (e) {
    if (reduce) return;
    var el = e.target.closest && e.target.closest("button, a.nav-item, .btn-submit, [data-ripple]");
    if (!el || el.disabled) return;
    var rect = el.getBoundingClientRect();
    var size = Math.max(rect.width, rect.height) * 2;
    var dot = document.createElement("span");
    dot.className = "ripple";
    dot.style.width = dot.style.height = size + "px";
    dot.style.left = (e.clientX - rect.left - size / 2) + "px";
    dot.style.top = (e.clientY - rect.top - size / 2) + "px";
    el.classList.add("ripple-host");
    el.appendChild(dot);
    dot.addEventListener("animationend", function () { dot.remove(); });
  }, { passive: true });

  // 2. Loading spinner on submit (also stops accidental double-taps creating duplicates)
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (e.defaultPrevented || !form || form.hasAttribute("data-no-loading")) return;
    var btn = e.submitter || form.querySelector('button[type="submit"], button:not([type])');
    if (!btn) return;
    // wait one tick: a disabled button would be left out of the submitted data
    setTimeout(function () { btn.classList.add("is-loading"); btn.disabled = true; }, 0);
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll(".is-loading").forEach(function (b) { b.classList.remove("is-loading"); b.disabled = false; });
    var leaving = document.querySelector(".page-leaving");
    if (leaving) leaving.classList.remove("page-leaving");
  });

  // 3. Fade out the page before moving to another page
  document.addEventListener("click", function (e) {
    if (reduce || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest && e.target.closest("a[href]");
    if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
    var href = a.getAttribute("href");
    if (!href || href.charAt(0) === "#") return;
    var url = new URL(a.href, location.href);
    if (url.origin !== location.origin || url.pathname.slice(-4) === ".csv") return;
    if (url.pathname === location.pathname && url.search === location.search) return;
    var area = document.querySelector(".page-transition");
    if (!area) return;
    e.preventDefault();
    area.classList.add("page-leaving");
    setTimeout(function () { location.href = a.href; }, 110);
  });

  function onReady(fn) {
    if (document.readyState !== "loading") fn(); else document.addEventListener("DOMContentLoaded", fn);
  }

  onReady(function () {
    // 4. Toast message: slide in, then disappear by itself
    var toast = document.getElementById("toast");
    if (toast) {
      var wait = toast.classList.contains("toast-success") ? 2600 : 4500;
      setTimeout(function () { toast.classList.add("toast-out"); setTimeout(function () { toast.remove(); }, 320); }, wait);
      toast.addEventListener("click", function () { toast.remove(); });
    }
    if (reduce) return;

    // 5. Cards in lists glide in one after another
    var lists = document.querySelectorAll(".scroll-area .space-y-2\\.5, .scroll-area .space-y-3, .scroll-area .space-y-3\\.5, .scroll-area .space-y-4");
    lists.forEach(function (box) {
      if (box.tagName === "FORM") return;
      Array.prototype.forEach.call(box.children, function (child, i) {
        child.classList.add("stagger-in");
        child.style.setProperty("--i", Math.min(i, 8));
      });
    });

    // 6. Progress bars and mini chart bars grow from zero
    function grow(el, prop) {
      var target = el.style[prop];
      if (!target) return;
      el.style[prop] = "0px";
      el.style.transition = "none";
      requestAnimationFrame(function () {
        requestAnimationFrame(function () {
          el.style.transition = prop + " .8s cubic-bezier(.22, 1, .36, 1)";
          el.style[prop] = target;
        });
      });
    }
    document.querySelectorAll('.scroll-area .rounded-full[style*="width"]').forEach(function (el) { grow(el, "width"); });
    document.querySelectorAll('.scroll-area .rounded-t-full[style*="height"]').forEach(function (el) { grow(el, "height"); });

    // 7. Money numbers count up
    function fmt(n) {
      var s = Math.abs(Math.round(n)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
      return (n < 0 ? "-" : "") + s;
    }
    document.querySelectorAll("[data-countup]").forEach(function (el) {
      var end = parseInt(el.getAttribute("data-countup"), 10);
      if (isNaN(end) || end === 0) return;
      var prefix = el.getAttribute("data-prefix") || "";
      var start = null;
      el.textContent = prefix + "0";
      requestAnimationFrame(function step(ts) {
        if (start === null) start = ts;
        var p = Math.min((ts - start) / 700, 1);
        el.textContent = prefix + fmt(end * (1 - Math.pow(1 - p, 3)));
        if (p < 1) requestAnimationFrame(step); else el.textContent = prefix + fmt(end);
      });
    });
  });
})();
