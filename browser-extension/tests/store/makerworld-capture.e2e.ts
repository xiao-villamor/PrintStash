/** Exercise the submitted ZIP with a real server. Only the MakerWorld side is a fixture. */
import assert from "node:assert/strict";

import { installChromeExtension } from "../e2e/_chrome_extension";
import { prepareCaptureServer, readJson } from "../support/capture-server";
import { captureUploadProxy } from "../support/capture-upload-proxy";

interface StoreBrowser {
  $(selector: string): {
    click(): Promise<void>;
    isSelected(): Promise<boolean>;
    setValue(value: string): Promise<void>;
    getText(): Promise<string>;
    waitForExist(): Promise<void>;
  };
  webExtensionInstall(parameters: {
    extensionData: { type: "path"; path: string };
  }): Promise<{ extension: string }>;
  addInitScript(
    script: (fixture: MakerWorldFixture) => void,
    fixture: MakerWorldFixture,
  ): Promise<{ remove(): Promise<void> }>;
  execute<T>(script: () => T): Promise<T>;
  url(url: string): Promise<void>;
  waitUntil(condition: () => Promise<boolean>, options?: { timeout: number }): Promise<void>;
}

declare const browser: StoreBrowser;
declare function before(callback: () => Promise<void>): void;
declare function after(callback: () => Promise<void>): void;
declare const chrome: {
  tabs: object;
  permissions: { contains(query: { origins?: string[] }): Promise<boolean> };
  scripting: object;
};

interface MakerWorldFixture {
  sourceId: string;
  challenge?: true;
  selectedSize?: number;
}

function makerWorldFixture({ sourceId, challenge, selectedSize = 16 }: MakerWorldFixture) {
  if (location.protocol !== "chrome-extension:" || location.pathname !== "/popup.html") return;
  const title = "Calibration cube";
  const downloadBase = "https://makerworld.bblmw.com/fixture/";
  const tab = {
    id: 42,
    title,
    url: `https://makerworld.com/en/models/${sourceId}-calibration-cube`,
  };
  Object.assign(chrome.tabs, { query: async () => [tab] });
  const allows = chrome.permissions.contains.bind(chrome.permissions);
  Object.assign(chrome.permissions, {
    contains: (query: { origins?: string[] }) =>
      query.origins?.every((origin) => /makerworld\.com|bblmw\.com/.test(origin))
        ? Promise.resolve(true)
        : allows(query),
  });
  Object.assign(chrome.scripting, {
    executeScript: async ({ args = [] }: { args?: unknown[] }) => {
      const [input] = args;
      if (input === "makerworld") return [{ result: [] }];
      if (input && typeof input === "object" && "sourceItemId" in input)
        return [
          {
            result: {
              ok: true,
              metadata: {
                fixtureVersion: "makerworld-design-service-v1",
                sourceItemId: sourceId,
                source: { title },
                files: [
                  { id: "first", filename: "café—第一.3mf", fileType: "other", sizeBytes: 16 },
                  {
                    id: "selected",
                    filename: "selected.3mf",
                    fileType: "other",
                    sizeBytes: selectedSize,
                  },
                ],
              },
            },
          },
        ];
      if (
        input &&
        typeof input === "object" &&
        "selectedIds" in input &&
        Array.isArray(input.selectedIds)
      ) {
        return [
          {
            result: challenge
              ? { ok: false, code: "challenge" }
              : {
                  ok: true,
                  links: input.selectedIds.map((id) => ({ id, url: `${downloadBase}${id}.3mf` })),
                },
          },
        ];
      }
      return [{ result: { pageTitle: title, jsonLd: [] } }];
    },
  });
  const fetchReal = window.fetch.bind(window);
  window.fetch = (input, init) => {
    if (typeof input === "string" && input.startsWith(downloadBase)) {
      const storageKey = `${sourceId}:${new URL(input).pathname}`;
      const count = Number(sessionStorage.getItem(storageKey)) + 1;
      sessionStorage.setItem(storageKey, String(count));
      const bytes = input.endsWith("/selected.3mf")
        ? new Uint8Array(selectedSize).fill(83)
        : new Uint8Array(16).fill(70);
      return Promise.resolve(new Response(bytes, { headers: { "Content-Type": "model/3mf" } }));
    }
    return fetchReal(input, init);
  };
}

interface PendingImport {
  id: number;
  state: string;
  source_url: string;
  manifest: {
    source: { provider: string; source_item_id: string };
    files: { name: string; size: number }[];
  };
}

describe("Chrome Web Store ZIP against a published PrintStash server", () => {
  let vault: string;
  let popup: string;
  let headers: { Authorization: string };
  let release: string;
  let proxy: Awaited<ReturnType<typeof captureUploadProxy>>;

  before(async () => {
    const base = process.env.PRINTSTASH_EXTENSION_CAPTURE_BASE_URL;
    const directory = process.env.PRINTSTASH_EXTENSION_DIST;
    const version = process.env.PRINTSTASH_EXTENSION_CAPTURE_VERSION;
    assert.ok(base && directory && version, "Run this spec with pnpm test:store-capture");
    proxy = await captureUploadProxy(base);
    vault = proxy.url;
    release = version;
    const prepared = await prepareCaptureServer(vault);
    headers = prepared.headers;
    const extensionId = await installChromeExtension(browser, directory);
    popup = `chrome-extension://${extensionId}/popup.html`;
    await browser.url(popup);
    await browser.$("#vault").setValue(vault);
    await browser.$("#pairing-code").setValue(prepared.pairing.code);
    if (await browser.$("#marketplace-access").isSelected())
      await browser.$("#marketplace-access-row label").click();
    await browser.$("#connect").click();
    await browser.waitUntil(
      async () => (await browser.$("#connection-title").getText()) === "Connected",
      { timeout: 10_000 },
    );
    if (release !== "0.15.1") {
      await browser.$("#tab-settings").click();
      if (!(await browser.$("#review-before-importing").isSelected()))
        await browser.$("label:has(#review-before-importing)").click();
      await browser.$("#tab-capture").click();
    }
  });

  after(async () => proxy?.close());

  async function onMakerWorld(fixture: MakerWorldFixture, test: () => Promise<void>) {
    const preload = await browser.addInitScript(makerWorldFixture, fixture);
    try {
      await test();
    } finally {
      await preload.remove();
    }
  }

  async function reviewPackages(fileNames: string[]) {
    await browser.url(popup);
    await browser.waitUntil(
      () =>
        browser.execute(() => {
          const button = document.querySelector<HTMLButtonElement>("#capture");
          return Boolean(button?.checkVisibility() && !button.disabled);
        }),
      { timeout: 10_000 },
    );
    await browser.$("#capture").click();
    for (const filename of ["café—第一.3mf", "selected.3mf"]) {
      const option = browser.$(`#candidate-list label:has([title="${filename}"]) input`);
      await option.waitForExist();
      if ((await option.isSelected()) !== fileNames.includes(filename)) await option.click();
    }
  }

  async function savedFor(sourceId: string) {
    const rows = await readJson<PendingImport[]>(
      await fetch(`${vault}/api/v1/inbox`, { headers }),
      "Pending Imports readback",
    );
    return rows.filter(({ source_url }) =>
      source_url.startsWith(`https://makerworld.com/en/models/${sourceId}-`),
    );
  }

  async function assertReview(sourceId: string, names: string[], selectedSize = 16) {
    try {
      await browser.waitUntil(
        async () => (await browser.$("#status-title-text").getText()) === "Sent to Pending Imports",
        { timeout: 10_000 },
      );
    } catch (error) {
      const status = await browser.$("#status").getText();
      throw new Error(`MakerWorld transfer did not reach Pending Imports. Popup: ${status}`, {
        cause: error,
      });
    }
    const inboxUrl = await browser.execute(
      () => document.querySelector<HTMLElement>("#open-inbox")?.dataset.url,
    );
    assert.ok(inboxUrl);
    const item = new URL(inboxUrl);
    assert.equal(item.origin, vault);
    assert.match(item.pathname, /^\/inbox\/\d+$/);
    const saved = await readJson<PendingImport>(
      await fetch(`${vault}/api/v1${item.pathname}`, { headers }),
      "Pending Import link readback",
    );
    assert.equal(saved.state, "review");
    assert.equal(saved.manifest.source.provider, "makerworld");
    assert.equal(saved.manifest.source.source_item_id, sourceId);
    assert.deepEqual(
      saved.manifest.files.map(({ name, size }) => ({ name, size })),
      names.map((name) => ({ name, size: name === "selected.3mf" ? selectedSize : 16 })),
    );
    assert.equal(
      (await savedFor(sourceId)).filter(({ state }) => state !== "dismissed").length,
      1,
      "Exactly one active Pending Import is expected",
    );
    return saved;
  }

  it("persists only the selected MakerWorld package in Pending Imports", async () => {
    await onMakerWorld({ sourceId: "1234" }, async () => {
      await reviewPackages(["selected.3mf"]);
      await browser.$("#capture").click();
      await assertReview("1234", ["selected.3mf"]);
    });
  });

  it("offers a manual attachment after a MakerWorld verification challenge", async () => {
    await onMakerWorld({ sourceId: "1235", challenge: true }, async () => {
      await reviewPackages(["selected.3mf"]);
      await browser.$("#capture").click();
      await browser.waitUntil(async () =>
        /MakerWorld did not authorize the automatic download/.test(
          await browser.$("#status").getText(),
        ),
      );
      assert.ok(
        await browser.execute(() =>
          document.querySelector("#manual-file-panel")?.checkVisibility(),
        ),
      );
      assert.deepEqual(await savedFor("1235"), []);
    });
  });

  it("recovers from a server error on the second file without duplicating the import", async () => {
    const names = ["café—第一.3mf", "selected.3mf"];
    await onMakerWorld({ sourceId: "1236" }, async () => {
      await reviewPackages(names);
      proxy.failUpload(2);
      await browser.$("#capture").click();
      await browser.waitUntil(async () =>
        /internal_server_error/.test(await browser.$("#status").getText()),
      );
      const before = await savedFor("1236");
      if (release === "0.15.1") {
        assert.ok(before.every(({ state }) => state === "dismissed"));
      } else {
        assert.deepEqual(
          before.map(({ state }) => state),
          ["captured"],
        );
      }

      await reviewPackages(names);
      await browser.$("#capture").click();
      const saved = await assertReview("1236", names);
      if (release !== "0.15.1") assert.equal(saved.id, before[0]?.id);
      assert.equal(
        await browser.execute(() => Number(sessionStorage.getItem("1236:/fixture/first.3mf"))),
        release === "0.15.1" ? 2 : 1,
      );
    });
  });

  it("transfers a package one byte above the multipart boundary", async () => {
    const partSize = 8 * 1024 * 1024;
    const selectedSize = partSize + 1;
    await onMakerWorld({ sourceId: "1238", selectedSize }, async () => {
      await reviewPackages(["selected.3mf"]);
      const uploadStart = proxy.uploads.length;
      await browser.$("#capture").click();
      await assertReview("1238", ["selected.3mf"], selectedSize);
      const uploads = proxy.uploads.slice(uploadStart);
      if (release === "0.15.1") {
        assert.deepEqual(
          uploads.map(({ size }) => size),
          [selectedSize],
        );
        assert.match(uploads[0]?.path ?? "", /capture-upload-slots\/[^/]+$/);
      } else {
        assert.deepEqual(
          uploads.map(({ size }) => size),
          [partSize, 1],
        );
        assert.match(uploads[0]?.path ?? "", /\/parts\/0$/);
        assert.match(uploads[1]?.path ?? "", /\/parts\/8388608$/);
      }
    });
  });

  it("requires reconnecting if the paired device is revoked during review", async () => {
    await onMakerWorld({ sourceId: "1237" }, async () => {
      await reviewPackages(["selected.3mf"]);
      const devices = await readJson<{ id: number }[]>(
        await fetch(`${vault}/api/v1/browser-pairings`, { headers }),
        "paired device list",
      );
      assert.equal(devices.length, 1);
      const revoked = await fetch(`${vault}/api/v1/browser-pairings/${devices[0]?.id}`, {
        method: "DELETE",
        headers,
      });
      assert.equal(revoked.status, 204, await revoked.text());
      await browser.$("#capture").click();
      await browser.waitUntil(async () =>
        browser.execute(
          () =>
            document
              .querySelector("#connection-detail")
              ?.textContent?.includes("Reconnect PrintStash") === true,
        ),
      );
      assert.deepEqual(await savedFor("1237"), []);
    });
  });
});
