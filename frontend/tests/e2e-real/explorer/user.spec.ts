/**
 * The explorer's user puts away what the last step left open, as a person would. What does not
 * go away is the product's fault, and must not be passed over.
 */
import { test as base, expect } from "@playwright/test";
import type { Installation } from "../harness/installation";
import { signInUser, type User } from "./user";

const ORIGIN = "http://page.test";
const PAGE = `<nav aria-label="Navigation"></nav>
<button>Upload</button>
<main>
  <div id="selection" hidden style="position: fixed; inset: 0; background: white">
    <button onclick="this.parentElement.hidden = true">Done</button>
  </div>
  <h1>anvil</h1>
  <button aria-label="Rename anvil">Rename</button>
  <button aria-label="Add anvil to favorites">Star</button>
</main>
<script>
  const rename = document.querySelector('[aria-label="Rename anvil"]');
  const input = Object.assign(document.createElement("input"), { ariaLabel: "Model name" });
  window.saved = [];
  rename.onclick = () => {
    rename.hidden = true;
    rename.after(input);
    input.focus();
  };
  input.onkeydown = ({ key }) => {
    if (key === "Enter") window.saved.push(input.value);
    if (key !== "Escape" || window.stuck) return;
    input.remove();
    rename.hidden = false;
  };
</script>`;
const LOGIN = `<form onsubmit="event.preventDefault(); fetch('/api/v1/auth/login', { method: 'POST' }).then(() => location.href = '/home')">
  <label>Username <input /></label><label>Password <input type="password" /></label>
  <button>Sign in</button>
</form>`;

const test = base.extend<{ user: User }>({
  user: async ({ browser }, provide) => {
    const context = await browser.newContext({ baseURL: ORIGIN });
    await context.route(`${ORIGIN}/**`, (route) => {
      const { pathname } = new URL(route.request().url());
      return route.fulfill({
        contentType: "text/html",
        body:
          pathname === "/login"
            ? LOGIN
            : pathname === "/home"
              ? `<nav aria-label="Navigation"><a href="/?type=all">Library</a></nav>`
              : PAGE,
      });
    });
    const admin = { username: "admin", password: "synthetic-password" };
    const installation: Installation = {
      home: "",
      dataRoot: "",
      origin: ORIGIN,
      api: ORIGIN,
      emulator: ORIGIN,
      admin,
    };
    const user = await signInUser(context, installation);
    context.setDefaultTimeout(1_000);
    await provide(user);
    await context.close();
  },
});

const rename = (to: string) => ({ act: "rename" as const, model: "anvil", to });

test.describe("the explorer's user", () => {
  test("a name that was not saved is given up for the next step", async ({ user }) => {
    await user.act({ ...rename("first"), trouble: "request-lost" });
    await user.page().locator("h1").click();
    await user.act(rename("second"));
    expect(await user.page().evaluate("window.saved")).toEqual(["first", "second"]);
  });

  test("a name editor that does not close stays in the way", async ({ user }) => {
    await user.act({ ...rename("first"), trouble: "request-lost" });
    await user.page().evaluate("window.stuck = true");
    await expect(user.act(rename("second"))).rejects.toThrow("Rename anvil");
    expect(await user.page().evaluate("window.saved")).toEqual(["first"]);
  });

  for (const trouble of ["refused", "request-lost"] as const)
    test(`a selection kept by a change that was ${trouble} is left`, async ({ user }) => {
      await user.act({ ...rename("first"), trouble });
      await user.page().evaluate("selection.hidden = false");
      await user.act(rename("second"));
      expect(await user.page().evaluate("window.saved")).toEqual(["first", "second"]);
    });

  test("a selection kept by a change that was done stays in the way", async ({ user }) => {
    await user.act(rename("first"));
    await user.page().evaluate("selection.hidden = false");
    await expect(user.act(rename("second"))).rejects.toThrow("intercepts pointer events");
  });

  for (const { asked, status } of [
    { asked: "/api/v1/printers/1/pause", status: 503 },
    { asked: "/api/v1/printers/1/ws-ticket", status: 200 },
    { asked: "/api/v1/fleet/compatibility", status: 200 },
  ])
    test(`a refusal answers ${asked} with ${status}`, async ({ user }) => {
      await user.act({ ...rename("first"), trouble: "refused" });
      const post = `fetch("${asked}", { method: "POST" }).then((answer) => answer.status)`;
      expect(await user.page().evaluate(post)).toBe(status);
    });
});
