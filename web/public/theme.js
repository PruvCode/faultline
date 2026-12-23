// Runs before first paint so the saved theme never flashes. A file, not inline: the CSP forbids inline scripts.
(function () {
  var saved = null;
  try {
    saved = localStorage.getItem("faultline.theme");
  } catch {
    // Storage can be blocked; the system theme still applies.
  }
  var dark = saved === "dark" || (saved !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
