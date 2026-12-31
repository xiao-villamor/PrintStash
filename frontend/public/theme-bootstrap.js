(function () {
  ["orca-plugin-defaults", "orca-host-theme-vars"].forEach(function (id) {
    var added = document.getElementById(id);
    if (added) added.remove();
  });
  try {
    var theme =
      localStorage.getItem("printstash.theme") ||
      localStorage.getItem("nexus3d.theme") ||
      (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light");
    var dark =
      theme === "dark" ||
      (theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.classList.toggle("dark", dark);

    var favicon = document.createElement("link");
    favicon.id = "app-favicon";
    favicon.rel = "icon";
    favicon.type = "image/svg+xml";
    favicon.href = dark ? "/icon-dark.svg?v=6" : "/icon-light.svg?v=6";
    document.head.appendChild(favicon);
  } catch {
    // Storage can be unavailable in hardened browser contexts. Light mode and
    // the manifest icon remain usable defaults when bootstrap cannot inspect it.
  }
})();
