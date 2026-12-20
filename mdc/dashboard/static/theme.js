// Applies the saved theme before the first paint (spec P11.4 "Theme switching").
// Loaded in <head> WITHOUT defer, so it runs before the body is drawn and the
// page never flashes the wrong theme. It only sets data-theme; app.js wires the
// System / Light / Dark control and listens for changes.
(function () {
  "use strict";
  var KEY = "tesar.theme";
  var choice = "system";
  try {
    var saved = window.localStorage.getItem(KEY);
    if (saved === "light" || saved === "dark" || saved === "system") {
      choice = saved;
    }
  } catch (e) {
    // localStorage can be disabled; fall back to the system preference.
  }
  var dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  var theme = choice === "system" ? (dark ? "dark" : "light") : choice;
  document.documentElement.dataset.theme = theme;
  document.documentElement.dataset.themeChoice = choice;
})();
