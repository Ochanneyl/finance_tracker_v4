// Light / dark / follow-device theme. Loaded in <head> so there is no white flash.
(function () {
  var KEY = "theme";
  function pref() { try { return localStorage.getItem(KEY) || "light"; } catch (e) { return "light"; } }
  function isDark(p) {
    return p === "dark" || (p === "system" && window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches);
  }
  function apply() {
    var dark = isDark(pref());
    document.documentElement.classList.toggle("dark", dark);
    var m = document.querySelector('meta[name="theme-color"]');
    if (m) m.setAttribute("content", dark ? "#1a1512" : "#fbf9f6");
  }
  window.getTheme = pref;
  window.setTheme = function (p) { try { localStorage.setItem(KEY, p); } catch (e) {} apply(); };
  apply();
  document.addEventListener("DOMContentLoaded", apply);
  if (window.matchMedia) {
    var mq = matchMedia("(prefers-color-scheme: dark)");
    if (mq.addEventListener) mq.addEventListener("change", apply); else if (mq.addListener) mq.addListener(apply);
  }
})();
