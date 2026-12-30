/** A member changes their own photo, visible in the account menu and the admin directory. */
import { authBundleFor, authedContext, expect, test } from "./helpers";
import { collapseNavigationSidebar, personRow } from "./util";

test.describe("Profile photos", () => {
  test("a member manages their profile photo", async ({ page, browser, baseURL }) => {
    const username = `avatar-${Date.now()}`;
    const password = "member-pass123";
    const created = await page.request.post("/api/v1/admin/users", {
      data: { username, password },
    });
    expect(created.status()).toBe(201);
    const member = await authedContext(browser, await authBundleFor(username, password));
    try {
      const profile = member.page;
      await profile.goto(`${baseURL}/`);
      await collapseNavigationSidebar(profile);
      await profile.goto(`${baseURL}/settings`);
      await profile.getByRole("button", { name: "My profile", exact: true }).click();
      const card = profile.getByRole("group", { name: "Profile photo" });
      const image = card.locator("img");
      const picker = card.getByLabel("Profile photo");
      await picker.setInputFiles("public/logo.png");
      await expect(image).toHaveJSProperty("naturalWidth", 192);
      await profile.reload();
      await expect(image).toHaveJSProperty("naturalWidth", 192);
      const previous = await image.getAttribute("src");
      if (!previous) throw new Error("The photo did not load");
      await picker.setInputFiles({
        name: "invalid.png",
        mimeType: "image/png",
        buffer: Buffer.from("invalid"),
      });
      await expect(card.getByRole("alert")).toBeVisible();
      await expect(image).toHaveAttribute("src", previous);
      await picker.setInputFiles({
        name: "new.png",
        mimeType: "image/png",
        buffer: await card.screenshot(),
      });
      await expect(card.getByRole("alert")).toHaveCount(0);
      await expect(image).not.toHaveAttribute("src", previous);
      await expect(image).toHaveJSProperty("naturalWidth", 192);
      await page.goto("/settings?section=access");
      const row = personRow(page, username);
      await expect(row.locator("img")).toHaveJSProperty("naturalWidth", 192);
      await card.getByRole("button", { name: "Remove photo" }).click();
      await expect(card.getByRole("button", { name: "Upload photo" })).toBeVisible();
      await profile.reload();
      await expect(card.getByRole("button", { name: "Upload photo" })).toBeVisible();
      await expect(image).toHaveCount(0);
      await page.reload();
      await expect(row).toBeVisible();
      await expect(row.locator("img")).toHaveCount(0);
    } finally {
      await member.context.close();
      await page.request.delete(`/api/v1/admin/users/${(await created.json()).id}`);
    }
  });
});
