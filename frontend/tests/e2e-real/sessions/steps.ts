import type { ModelRead, PrinterRead } from "@/types";
import { expect, type Locator, type Page } from "@playwright/test";
import type { Admin } from "../harness/installation";
import { gcodeFor, selectUploadCollection, stlFor } from "../util";

type Method = "POST" | "PATCH" | "PUT" | "DELETE" | "GET";

/** Fill the sign-in form that the page already shows. */
export async function fillSignIn(page: Page, { username, password }: Admin): Promise<void> {
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

export async function expectSignedInAs(page: Page, { username }: Admin): Promise<void> {
  await page.getByRole("button", { name: "My workspace" }).click();
  await expect(page.locator(".workspace-menu").getByText(username, { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
}

export async function signIn(page: Page, account: Admin): Promise<void> {
  await page.goto("/login");
  await fillSignIn(page, account);
  await page
    .getByRole("navigation", { name: "Navigation", exact: true })
    .getByRole("link", { name: "Library", exact: true })
    .click();
  await expect(page.getByRole("button", { name: "Upload", exact: true })).toBeVisible();
}

export async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "My workspace" }).click();
  await page.getByRole("menuitem", { name: "Log out", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
}

export async function openModel(page: Page, { id, name }: ModelRead): Promise<void> {
  await page.goto(`/models/${id}`);
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
}

/** Open the description editor of the Model on screen and type, without saving. */
export async function draftDescription(page: Page, text: string): Promise<Locator> {
  await page
    .getByRole("region", { name: "Model details", exact: true })
    .getByRole("button", { name: "Add description", exact: true })
    .click();
  const editor = page.getByRole("dialog", { name: "Add description" });
  await editor.getByRole("textbox", { name: "Description", exact: true }).fill(text);
  return editor;
}

export async function save(editor: Locator): Promise<void> {
  await editor.getByRole("button", { name: "Save changes", exact: true }).click();
}

export type HeldAnswer = {
  answered: Promise<{ status: number; body: string }>;
  release: () => Promise<void>;
};

/** Let the next such request reach the server, and keep its answer from the page. */
export async function holdAnswer(page: Page, method: Method, path: RegExp): Promise<HeldAnswer> {
  const answered = Promise.withResolvers<{ status: number; body: string }>();
  const released = Promise.withResolvers<void>();
  const delivered = Promise.withResolvers<void>();
  await page.route(
    ({ pathname }) => path.test(pathname),
    async (route) => {
      if (route.request().method() !== method) return route.fallback();
      const response = await route.fetch();
      answered.resolve({ status: response.status(), body: await response.text() });
      await released.promise;
      await route.fulfill({ response }).finally(delivered.resolve);
    },
  );
  const release = () => {
    released.resolve();
    return delivered.promise;
  };
  return { answered: answered.promise, release };
}

/** Keep the page from learning anything new until the returned release, while its writes go on. */
export async function holdReads(page: Page): Promise<() => void> {
  const released = Promise.withResolvers<void>();
  await page.route("**/api/v1/**", async (route) => {
    if (route.request().method() === "GET") await released.promise;
    await route.fallback();
  });
  return released.resolve;
}

/** The API requests of a page that can change something, as `METHOD path`. */
export function recordWrites(page: Page): string[] {
  const writes: string[] = [];
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/api/") && !["GET", "HEAD", "OPTIONS"].includes(request.method()))
      writes.push(`${request.method()} ${pathname}`);
  });
  return writes;
}

/** Start an upload from the Library, as far as the browser can take it by itself. */
export async function startUpload(page: Page, name: string, collection: string): Promise<void> {
  await page.getByRole("button", { name: "Upload", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload model" });
  await page.locator('input[accept=".gcode,.g,.gco,.bgcode,.gcode.3mf"]').setInputFiles({
    name: `${name}.gcode`,
    mimeType: "text/plain",
    buffer: Buffer.from(gcodeFor(name)),
  });
  await dialog.getByLabel("Model name").fill(name);
  await selectUploadCollection(page, dialog, collection);
  await page.getByRole("button", { name: /upload to library/i }).click();
  await expect(dialog).toHaveCount(0);
}

/** Start one upload per name. The browser sends the files one after another. */
export async function startUploads(page: Page, names: string[], collection: string): Promise<void> {
  await page.getByRole("button", { name: "Upload", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Upload model" });
  await dialog.getByRole("tab", { name: "Bulk", exact: true }).click();
  await dialog.locator('input[type="file"][multiple]:not([webkitdirectory])').setInputFiles(
    names.map((name) => ({
      name: `${name}.stl`,
      mimeType: "model/stl",
      buffer: Buffer.from(stlFor(name)),
    })),
  );
  await selectUploadCollection(page, dialog, collection);
  await dialog
    .getByRole("button", { name: /upload/i })
    .last()
    .click();
  await expect(dialog).toHaveCount(0);
}

/** Choose a Model's only Revision in the queue dialog of a printer, without adding it. */
export async function draftQueueJob(page: Page, printer: PrinterRead, model: ModelRead) {
  await page.goto(`/printers/${printer.id}`);
  await page
    .getByRole("region", { name: "Current job" })
    .getByRole("button", { name: "Add to queue" })
    .click();
  const dialog = page.getByRole("dialog", { name: "Add to queue" });
  await dialog.getByRole("button", { name: "Model", exact: true }).click();
  const picker = page.getByRole("dialog", { name: "Model", exact: true });
  await picker.getByRole("button", { name: model.name }).click();
  await picker.getByRole("button", { name: /Revision 1/ }).click();
  await dialog.getByText("Allow material or nozzle mismatch", { exact: true }).click();
  return dialog;
}

/** The tasks that the page lists as its own. */
export async function openTasks(page: Page): Promise<Locator> {
  await page.getByRole("button", { name: "Notifications" }).click();
  return page.getByRole("dialog", { name: "Notifications" });
}

/** The live connections of a page to one address, as they open and close. */
export function followConnections(page: Page, path: string) {
  const connections = { opened: 0, closed: 0 };
  page.on("websocket", (socket) => {
    if (new URL(socket.url()).pathname !== path) return;
    connections.opened += 1;
    socket.on("close", () => (connections.closed += 1));
  });
  return connections;
}
