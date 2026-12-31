/** Runs in the browser, with expected identities and media availability from the corpus. */
export function installObserver({ user, locale, target }) {
  localStorage.setItem("printstash.user", JSON.stringify(user));
  localStorage.setItem("printstash.locale", locale);
  sessionStorage.setItem("ps-filter-expanded", JSON.stringify(target.expanded));
  const clockKey = "printstash:performance-navigation-start";
  const startedAt = Number(sessionStorage.getItem(clockKey) ?? performance.timeOrigin);
  let stop = () => {};
  window.observeLibrary = (expected, started = performance.now()) => {
    stop();
    sessionStorage.setItem(clockKey, String(performance.timeOrigin + started));
    const state = (window.libraryObservation = {
      started,
      content: null,
      tree: null,
      media: null,
      complete: null,
      errors: [],
      visibleImages: 0,
      pendingDerivatives: 0,
      missingDerivatives: 0,
    });
    const decoded = new WeakSet();
    const decoding = new WeakSet();
    let consecutive = 0,
      frame = 0,
      alive = true;
    const visible = (element) => {
      const rect = element?.getBoundingClientRect();
      return (
        rect &&
        rect.width > 0 &&
        rect.height > 0 &&
        rect.top < innerHeight &&
        rect.bottom > 0 &&
        rect.left < innerWidth &&
        rect.right > 0
      );
    };
    const tick = () => {
      if (!alive) return;
      const main = document.querySelector("main");
      const url = new URL(location.href);
      const title = main?.querySelector("h1")?.textContent?.trim();
      const links = [...document.querySelectorAll("main [data-library-entry]")];
      const identities = [...new Set(links.map((a) => a.getAttribute("data-library-entry")))];
      const folders = [...document.querySelectorAll("main [data-collection-path]")];
      const content =
        url.pathname === "/" &&
        (url.searchParams.get("c") ?? null) === expected.collection &&
        (url.searchParams.get("q") ?? "") === (expected.query ?? "") &&
        title === expected.titles[locale] &&
        (!expected.folders ||
          JSON.stringify(folders.map((e) => e.getAttribute("data-collection-path"))) ===
            JSON.stringify(expected.folders)) &&
        JSON.stringify(identities) === JSON.stringify(expected.entries.map((e) => e.path));
      const tree =
        [...document.querySelectorAll("aside.bg-sidebar")].find(visible) ??
        [...document.querySelectorAll('[role="dialog"]')].find(
          (element) =>
            visible(element) &&
            /^(Collections|Colecciones|Filters|Filtros)$/.test(
              element.getAttribute("aria-label") ?? "",
            ),
        );
      const branchNames = tree
        ? [...tree.querySelectorAll("button")].map(
            (b) => b.getAttribute("aria-label") ?? b.textContent?.trim(),
          )
        : [];
      const leafNames = tree
        ? [...tree.querySelectorAll('[role="button"][title], [role="treeitem"][title]')].map(
            (e) => e.title,
          )
        : [];
      const buttons = [...(tree?.querySelectorAll("button") ?? [])];
      // Old-image baselines have no identity attributes. Candidate acceptance
      // requires corpus paths; duplicate display names cannot satisfy them.
      const branchButtons = expected.branchPaths
        ? expected.branchPaths.map((path) =>
            buttons.find((button) => button.getAttribute("data-outliner-collection") === path),
          )
        : expected.branches.map((name) =>
            buttons.find(
              (button) =>
                (button.getAttribute("aria-label") ?? button.textContent?.trim()) === name,
            ),
          );
      const leafPaths = tree
        ? [...tree.querySelectorAll("[data-outliner-entry]")].map((node) =>
            node.getAttribute("data-outliner-entry"),
          )
        : [];
      const leavesReady = expected.leafPaths
        ? expected.leafPaths.every((path) => leafPaths.includes(path))
        : expected.leaves.every((name) => leafNames.includes(name));
      const treeReady =
        !!tree &&
        branchButtons.every((button) => {
          const bounds = button?.getBoundingClientRect();
          return (
            bounds &&
            bounds.width >= 40 &&
            bounds.height > 0 &&
            bounds.left >= 0 &&
            bounds.right <= innerWidth
          );
        }) &&
        leavesReady;
      if (
        content &&
        branchButtons.every(Boolean) &&
        branchButtons.some((button) => button.getBoundingClientRect().width < 40)
      )
        if (!state.errors.includes("unusable_tree_control"))
          state.errors.push("unusable_tree_control");
      state.debug = {
        title,
        collection: url.searchParams.get("c"),
        query: url.searchParams.get("q"),
        identities,
        branchNames,
        leafNames,
      };
      const search = [...document.querySelectorAll("[data-model-search]")].find(visible);
      const filters = [...document.querySelectorAll("button")].find(
        (button) =>
          visible(button) &&
          (button.getAttribute("aria-label") ?? button.textContent?.trim()) ===
            (locale === "en" ? "Filters" : "Filtros"),
      );
      const treeToggles = [...document.querySelectorAll("header button")].filter(
        (button) =>
          button.getAttribute("aria-controls") === "mobile-collections-pane" ||
          /^(Toggle sidebar|Alternar barra lateral)$/.test(button.getAttribute("aria-label") ?? ""),
      );
      // Current mobile Collections has its own header command. The Filters
      // fallback exists only for old-image baselines with no such command.
      const mobileTreeControl = treeToggles.length ? treeToggles.find(visible) : filters;
      const controlsReady =
        visible(search) &&
        !search.disabled &&
        !search.readOnly &&
        (innerWidth >= 768 || (visible(mobileTreeControl) && !mobileTreeControl.disabled));
      const delta = () => performance.now() - started;
      if (content && state.content === null) state.content = delta();
      if (treeReady && state.tree === null) state.tree = delta();
      let media = content;
      state.visibleImages = 0;
      state.pendingDerivatives = 0;
      state.missingDerivatives = 0;
      if (content)
        for (const entry of expected.entries) {
          const link = links.find((a) => a.getAttribute("data-library-entry") === entry.path);
          const card = link?.closest("article") ?? link;
          if (!visible(card)) continue;
          const container = card?.querySelector("[data-library-thumbnail]");
          if (!container) {
            media = false;
            continue;
          }
          if (!visible(container)) continue;
          if (entry.media === "pending" || entry.media === "missing") {
            if (container.getAttribute("data-library-thumbnail") !== "missing") media = false;
            if (entry.media === "pending") state.pendingDerivatives++;
            else state.missingDerivatives++;
            continue;
          }
          if (entry.media !== "available")
            throw new Error("Corpus requires explicit media availability");
          state.visibleImages++;
          if (container.getAttribute("data-library-thumbnail") === "failed") {
            if (!state.errors.includes(entry.path)) state.errors.push(entry.path);
          }
          const image = container.querySelector("img");
          if (!image || !image.complete || !image.naturalWidth) {
            media = false;
            continue;
          }
          if (!decoded.has(image) && !decoding.has(image)) {
            decoding.add(image);
            image.decode().then(
              () => {
                if (alive) decoded.add(image);
              },
              () => {
                if (alive) state.errors.push(entry.path);
              },
            );
          }
          if (!decoded.has(image)) media = false;
        }
      if (media && state.media === null) state.media = delta();
      if (content && treeReady && media && controlsReady && !state.errors.length) {
        consecutive++;
        if (consecutive >= 2) {
          state.complete = delta();
          return;
        }
      } else consecutive = 0;
      frame = requestAnimationFrame(tick);
    };
    stop = () => {
      alive = false;
      cancelAnimationFrame(frame);
    };
    frame = requestAnimationFrame(tick);
  };
  window.observeLibrary(target, startedAt - performance.timeOrigin);
}

/** Arm before automation waits; measure from the browser's actual input event. */
export function observeInteraction(element, { event, target }) {
  element.addEventListener(
    event,
    () => {
      const started = performance.now();
      const pending = [...document.querySelectorAll('[data-library-thumbnail="pending"]')].filter(
        (image) => {
          const bounds = image.getBoundingClientRect();
          return (
            bounds.width > 0 &&
            bounds.height > 0 &&
            bounds.top < innerHeight &&
            bounds.bottom > 0 &&
            bounds.left < innerWidth &&
            bounds.right > 0
          );
        },
      ).length;
      window.observeLibrary(target, started);
      window.libraryObservation.sourcePendingImages = pending;
    },
    { once: true, capture: true },
  );
}

/** Runs in the page: only the committed history destination can supply phases. */
export function currentNavigationStart() {
  const current = performance.getEntriesByName("printstash:navigation:current").at(-1)?.detail;
  if (!current?.active || current.historyKey !== (history.state?.__TSR_key ?? "default"))
    return null;
  return (
    performance.getEntriesByName(`printstash:navigation:${current.navigation}:start`)[0] ?? null
  );
}

/** A zero-reaction-time mobile gesture; readiness is still observed independently. */
export function openAvailableLibraryTree() {
  const drawer = [...document.querySelectorAll('[role="dialog"]')].find((node) =>
    /^(Collections|Colecciones|Filters|Filtros)$/.test(node.getAttribute("aria-label") ?? ""),
  );
  if (drawer) return drawer.getAttribute("data-state") === "open";
  const treeToggles = [...document.querySelectorAll("header button")].filter(
    (node) =>
      node.getAttribute("aria-controls") === "mobile-collections-pane" ||
      /^(Toggle sidebar|Alternar barra lateral)$/.test(node.getAttribute("aria-label") ?? ""),
  );
  const candidates = treeToggles.length
    ? treeToggles
    : [...document.querySelectorAll("main button")].filter((node) =>
        /^(Filters|Filtros)$/.test((node.getAttribute("aria-label") ?? node.textContent).trim()),
      );
  const button = candidates.find((node) => {
    if (node.disabled) return false;
    const bounds = node.getBoundingClientRect();
    if (bounds.width <= 0 || bounds.height <= 0) return false;
    const hit = document.elementFromPoint(
      bounds.left + bounds.width / 2,
      bounds.top + bounds.height / 2,
    );
    return hit !== null && node.contains(hit);
  });
  if (!button) return false;
  button.click();
  return true;
}
