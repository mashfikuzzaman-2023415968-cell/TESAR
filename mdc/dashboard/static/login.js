// Login page enhancement: the show/hide toggle for the token field.
// Without JavaScript the button stays hidden and the field is a plain password
// field, so signing in never depends on this file (spec P11.4 login page).
(function () {
  "use strict";
  var input = document.getElementById("token");
  var toggle = document.getElementById("toggle-token");
  if (!input || !toggle) {
    return;
  }
  toggle.hidden = false;
  toggle.addEventListener("click", function () {
    var show = input.type === "password";
    input.type = show ? "text" : "password";
    toggle.textContent = show ? "Hide" : "Show";
    toggle.setAttribute("aria-pressed", show ? "true" : "false");
    input.focus();
  });
})();
