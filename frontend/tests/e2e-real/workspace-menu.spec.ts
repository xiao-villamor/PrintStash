/** The signed-in workspace menu exposes MCP setup from the Library. */
import { expect, test } from "./helpers";
import { collapseNavigationSidebar } from "./util";

test.describe("Workspace menu", () => {
  test("opens the MCP provider chooser from My workspace", async ({ page }) => {
    await page.goto("/");
    await collapseNavigationSidebar(page);
    const workspace = page.getByRole("button", { name: "My workspace" });
    await workspace.focus();
    await workspace.press("Enter");
    const trigger = page.getByRole("menuitem", { name: "Connect MCP" });
    await trigger.focus();
    await trigger.press("ArrowRight");
    const providers = page.getByRole("menu", { name: "Connect MCP" });
    await expect(providers.getByRole("menuitem", { name: /^Claude/ })).toBeVisible();
    await expect(providers.getByRole("menuitem", { name: "ChatGPT" })).toBeVisible();
    await expect(providers.getByRole("menuitem", { name: /^Other AI assistants/ })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(workspace).toBeFocused();
  });
});
