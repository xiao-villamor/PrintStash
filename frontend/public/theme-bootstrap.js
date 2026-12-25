(function () {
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

(function () {
  const RELOAD_LIMIT = 3;
  const RELOAD_WINDOW_MS = 5 * 60_000;
  const RELOADS_KEY = "printstash.reloads";
  const PROBE_MAX_MS = 5_000;
  const PROBE_TIMEOUT_MS = 10_000;
  const PROXY_FAILURE_STATUSES = [502, 503, 504];
  const OWN_CODE = /\/assets\/|module script/i;

  let failure = null;
  document.documentElement.dataset.startupWatched = "";

  function started() {
    return Boolean(document.getElementById("root")?.childElementCount);
  }

  function recentReloads() {
    try {
      const { count, at } = JSON.parse(sessionStorage.getItem(RELOADS_KEY)) ?? { count: 0, at: 0 };
      return Date.now() - at < RELOAD_WINDOW_MS ? count : 0;
    } catch {
      return RELOAD_LIMIT;
    }
  }

  function claimReload(limit) {
    const count = recentReloads() + 1;
    if (count > limit) return false;
    try {
      sessionStorage.setItem(RELOADS_KEY, JSON.stringify({ count, at: Date.now() }));
      return true;
    } catch {
      return false;
    }
  }

  function forgetReloads() {
    try {
      sessionStorage.removeItem(RELOADS_KEY);
    } catch {
      return;
    }
  }

  function show(state) {
    const notice = document.getElementById("startup-notice");
    if (!notice) return;
    notice.hidden = state === null;
    for (const text of notice.querySelectorAll("[data-state]"))
      text.hidden = text.dataset.state !== state;
  }

  async function serverAnswers() {
    try {
      const { status } = await fetch("/api/v1/health", {
        cache: "no-store",
        signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
      });
      return !PROXY_FAILURE_STATUSES.includes(status);
    } catch {
      return false;
    }
  }

  function finish() {
    const { href, atStart, wasUnreachable } = failure;
    const obsolete = atStart ? started() : location.href !== href;
    if (!obsolete && claimReload(wasUnreachable ? RELOAD_LIMIT : 1)) return location.reload();
    failure = null;
    show(atStart && !obsolete ? "failed" : null);
    dispatchEvent(new Event("printstash:code-abandoned"));
  }

  async function probe() {
    failure.timer = null;
    if (document.hidden) return;
    failure.probing = true;
    const answers = await serverAnswers();
    failure.probing = false;
    if (answers) return finish();
    failure.wasUnreachable = true;
    show("unreachable");
    schedule(Math.min(PROBE_MAX_MS, 1_000 * 2 ** failure.attempts++));
  }

  function schedule(delay) {
    failure.timer = setTimeout(probe, delay * (1 - Math.random() / 2));
  }

  function probeSoon() {
    if (!failure || failure.probing || document.hidden) return;
    clearTimeout(failure.timer);
    failure.attempts = 0;
    schedule(1_000);
  }

  function recover(atStart) {
    if (failure) return true;
    if (recentReloads() >= RELOAD_LIMIT) {
      if (atStart) show("failed");
      return false;
    }
    failure = {
      href: location.href,
      atStart,
      attempts: 0,
      timer: null,
      probing: false,
      wasUnreachable: false,
    };
    void probe();
    return true;
  }

  function failedToStart(isOurs) {
    if (isOurs && !started()) recover(true);
  }

  addEventListener(
    "error",
    ({ target, filename }) =>
      failedToStart(filename ? OWN_CODE.test(filename) : target.matches?.('script[type="module"]')),
    true,
  );
  addEventListener("unhandledrejection", ({ reason }) =>
    failedToStart(OWN_CODE.test(`${reason?.message} ${reason?.stack}`)),
  );
  addEventListener("printstash:code-lost", (event) => {
    if (recover(false)) event.preventDefault();
  });
  addEventListener("online", probeSoon);
  document.addEventListener("visibilitychange", probeSoon);
  addEventListener("click", ({ target }) => {
    if (target.closest?.("#startup-notice a")) forgetReloads();
  });
})();
