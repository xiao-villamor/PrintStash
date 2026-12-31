import { expect, type Locator, type Page } from "@playwright/test";

/** Follow the visible recovery once; repeated conflicts still fail the caller. */
export async function refreshLibrary(page: Page): Promise<void> {
  const main = page.getByRole("main");
  const refresh = main.getByRole("button", { name: "Refresh library", exact: true });
  const acknowledged = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      url.pathname === "/api/v1/models/browse" &&
      !url.searchParams.has("cursor") &&
      response.status() === 200
    );
  });
  await refresh.click();
  await acknowledged;
  await expect(refresh).toBeHidden();
  await expect(main).toHaveAttribute("aria-busy", "false");
}

/** Establish content before testing a visit's stable ordering or navigation. */
export async function settleLibraryRead(page: Page, content: Locator): Promise<void> {
  const refresh = page.getByRole("main").getByRole("button", {
    name: "Refresh library",
    exact: true,
  });
  await expect(content.or(refresh).first()).toBeVisible();
  if (await refresh.isVisible()) await refreshLibrary(page);
  await expect(content).toBeVisible();
}

/**
 * Rows are measured on the frames after they mount and move what follows them.
 * Return the entry's top once it and the scroll position hold for three frames,
 * so the test reads the same position the Library captures next.
 */
export async function settledTop(entry: Locator): Promise<number> {
  return entry.evaluate(async (node) => {
    const main = node.closest("main");
    if (!main) throw new Error("Library entry outside main");
    let settled = 0;
    let last = "";
    while (settled < 3) {
      await new Promise(requestAnimationFrame);
      const now = `${main.scrollTop}:${node.getBoundingClientRect().top}`;
      settled = now === last ? settled + 1 : 0;
      last = now;
    }
    return node.getBoundingClientRect().top;
  });
}
