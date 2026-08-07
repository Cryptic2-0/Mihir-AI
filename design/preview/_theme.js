// Preview harness only. Cycles the five themes so a reviewer can compare them
// on the same screen before the project commits to one.
//
// In the real app this is a single line: set data-theme on <html>. The shipped
// React app does the equivalent by writing the same variables onto its shell
// element — see frontend/src/theme.js.
(function () {
  var THEMES = [
    { theme: "mill", label: "Mill — steel grey" },
    { theme: "foundry", label: "Foundry — kraft & rust" },
    { theme: "ledger", label: "Ledger — audit paper" },
    { theme: "survey", label: "Survey — field green" },
    { theme: "signal", label: "Signal — telemetry" },
  ];

  function apply(i) {
    var t = THEMES[i];
    document.documentElement.setAttribute("data-theme", t.theme);
    var label = document.querySelector("[data-theme-label]");
    if (label) label.textContent = t.label;
    try {
      localStorage.setItem("vv-preview-theme", String(i));
    } catch (e) {}
  }

  var idx = 0;
  try {
    idx = parseInt(localStorage.getItem("vv-preview-theme") || "0", 10) || 0;
  } catch (e) {}
  if (idx < 0 || idx >= THEMES.length) idx = 0;

  document.addEventListener("DOMContentLoaded", function () {
    apply(idx);
    var btn = document.querySelector("[data-theme-toggle]");
    if (btn) {
      btn.addEventListener("click", function () {
        idx = (idx + 1) % THEMES.length;
        apply(idx);
      });
    }
    // The five dots in a real header. Here they double as the picker, so the
    // component and the switcher are the same control.
    var dots = document.querySelectorAll("[data-theme-pick]");
    Array.prototype.forEach.call(dots, function (dot, i) {
      dot.addEventListener("click", function () {
        idx = i;
        apply(idx);
      });
    });
  });
})();
