/** Exercise the submitted ZIP with a real server and controlled marketplace responses. */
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
  addInitScript<Fixture>(
    script: (fixture: Fixture) => void,
    fixture: Fixture,
  ): Promise<{ remove(): Promise<void> }>;
  execute<T>(script: () => T): Promise<T>;
  reloadSession(): Promise<string>;
  url(url: string): Promise<void>;
  waitUntil(condition: () => Promise<boolean>, options?: { timeout: number }): Promise<void>;
}

declare const browser: StoreBrowser;
declare function before(callback: () => Promise<void>): void;
declare function after(callback: () => Promise<void>): void;
declare const chrome: {
  storage: {
    local: { get(key: string): Promise<{ deviceCredential?: string }> };
  };
  tabs: object;
  permissions: {
    contains(query: { origins?: string[] }): Promise<boolean>;
    request(query: { origins?: string[] }): Promise<boolean>;
  };
  scripting: object;
};

interface MakerWorldFixture {
  avif?: boolean;
  sourceId: string;
  challenge?: true;
  selectedSize?: number;
}

function makerWorldFixture({ sourceId, challenge, selectedSize = 16, avif }: MakerWorldFixture) {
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
      if (input === "makerworld") return [{ result: avif ? [downloadBase + "cover.jpg"] : [] }];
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
                  {
                    id: "first",
                    filename: "café—第一.3mf",
                    fileType: "other",
                    sizeBytes: 16,
                    profile: { id: "first", name: ">14h print", origin: "provider" },
                  },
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
      if (avif && input.endsWith("/cover.jpg")) {
        // A 2×2 red AVIF encoded by libaom. CDNs may serve AVIF at a JPEG URL.
        const bytes = Uint8Array.from(
          atob(
            "AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAAD5bWV0YQAAAAAAAAAvaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAFBpY3R1cmVIYW5kbGVyAAAAAA5waXRtAAAAAAABAAAAHmlsb2MAAAAARAAAAQABAAAAAQAAASEAAAAbAAAAKGlpbmYAAAAAAAEAAAAaaW5mZQIAAAAAAQAAYXYwMUNvbG9yAAAAAGppcHJwAAAAS2lwY28AAAAUaXNwZQAAAAAAAAACAAAAAgAAABBwaXhpAAAAAAMICAgAAAAMYXYxQ4EADAAAAAATY29scm5jbHgAAgACAAIAAAAAF2lwbWEAAAAAAAAAAQABBAECgwQAAAAjbWRhdAoFGAA2wCAyEhgAAABQAABAA1Lt5xf080WmIA==",
          ),
          (c) => c.charCodeAt(0),
        );
        return Promise.resolve(new Response(bytes, { headers: { "Content-Type": "image/avif" } }));
      }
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

function denyPrintablesPermission(_fixture: null) {
  if (location.protocol !== "chrome-extension:" || location.pathname !== "/popup.html") return;
  Object.assign(chrome.tabs, {
    query: async () => [
      {
        id: 42,
        title: "Printables manual attachment",
        url: "https://www.printables.com/model/2345-manual-attachment",
      },
    ],
  });
  const contains = chrome.permissions.contains.bind(chrome.permissions);
  const request = chrome.permissions.request.bind(chrome.permissions);
  const asksForMetadata = ({ origins }: { origins?: string[] }) =>
    origins?.includes("https://api.printables.com/*") === true;
  Object.assign(chrome.permissions, {
    contains: (query: { origins?: string[] }) =>
      asksForMetadata(query)
        ? Promise.resolve(false)
        : query.origins?.includes("https://*.printables.com/*")
          ? Promise.resolve(true)
          : contains(query),
    request: (query: { origins?: string[] }) =>
      asksForMetadata(query) ? Promise.resolve(false) : request(query),
  });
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
  let directory: string;
  let usedPairingCode: string;
  let proxy: Awaited<ReturnType<typeof captureUploadProxy>>;

  before(async () => {
    const base = process.env.PRINTSTASH_EXTENSION_CAPTURE_BASE_URL;
    const extensionDirectory = process.env.PRINTSTASH_EXTENSION_DIST;
    const version = process.env.PRINTSTASH_EXTENSION_CAPTURE_VERSION;
    assert.ok(base && extensionDirectory && version, "Run this spec with pnpm test:store-capture");
    directory = extensionDirectory;
    proxy = await captureUploadProxy(base);
    vault = proxy.url;
    release = version;
    const prepared = await prepareCaptureServer(vault);
    headers = prepared.headers;
    usedPairingCode = prepared.pairing.code;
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

  async function withFixture<Fixture>(
    script: (fixture: Fixture) => void,
    fixture: Fixture,
    test: () => Promise<void>,
  ) {
    const preload = await browser.addInitScript(script, fixture);
    try {
      await test();
    } finally {
      await preload.remove();
    }
  }

  async function openCapture() {
    await browser.url(popup);
    await browser.waitUntil(
      () =>
        browser.execute(() => {
          const button = document.querySelector<HTMLButtonElement>("#capture");
          return Boolean(button?.checkVisibility() && !button.disabled);
        }),
      { timeout: 10_000 },
    );
  }

  async function reviewPackages(fileNames: string[]) {
    await openCapture();
    await browser.$("#capture").click();
    await browser.$("#candidate-list input").waitForExist();
    // Files have their own page: open it unless the review already did.
    const onFilesPage = () =>
      browser.execute(() => document.querySelector("#candidate-panel")?.checkVisibility() === true);
    if (!(await onFilesPage())) await browser.$("#change-files").click();
    await browser.waitUntil(onFilesPage);
    for (const filename of ["café—第一.3mf", "selected.3mf"]) {
      const option = browser.$(`#candidate-list label:has([title="${filename}"]) input`);
      await option.waitForExist();
      if ((await option.isSelected()) !== fileNames.includes(filename)) await option.click();
    }
    await browser.$("#page-done").click();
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

  async function persistedReview() {
    try {
      await browser.waitUntil(
        async () => (await browser.$("#status-title-text").getText()) === "Sent to Pending Imports",
        { timeout: 10_000 },
      );
    } catch (error) {
      const status = await browser.$("#status").getText();
      throw new Error(`Transfer did not reach Pending Imports. Popup: ${status}`, {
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
    return saved;
  }

  async function assertReview(sourceId: string, names: string[], selectedSize = 16) {
    const saved = await persistedReview();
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

  it("retains the pairing credential after restarting Chrome", async () => {
    const credentialFingerprint = () =>
      browser.execute(async () => {
        const { deviceCredential } = await chrome.storage.local.get("deviceCredential");
        if (!deviceCredential) return null;
        const digest = await crypto.subtle.digest(
          "SHA-256",
          new TextEncoder().encode(deviceCredential),
        );
        return Array.from(new Uint8Array(digest)).join(",");
      });
    const beforeRestart = await credentialFingerprint();
    assert.ok(beforeRestart);

    await browser.reloadSession();
    const extensionId = await installChromeExtension(browser, directory);
    assert.equal(`chrome-extension://${extensionId}/popup.html`, popup);
    await browser.url(popup);
    await browser.waitUntil(
      async () => (await browser.$("#connection-title").getText()) === "Connected",
    );
    assert.ok(
      (await credentialFingerprint()) === beforeRestart,
      "Chrome lost the original pairing credential",
    );
  });

  it("keeps the existing connection after rejecting a used pairing code", async () => {
    await browser.$("#edit-connection").click();
    await browser.$("#pairing-code").setValue(usedPairingCode);
    if (await browser.$("#marketplace-access").isSelected())
      await browser.$("#marketplace-access-row label").click();
    await browser.$("#connect").click();
    await browser.waitUntil(() =>
      browser.execute(
        () => document.querySelector("#pairing-code")?.getAttribute("aria-invalid") === "true",
      ),
    );
    await browser.$("#cancel-edit").click();
    await browser.url(popup);
    await browser.waitUntil(
      async () => (await browser.$("#connection-title").getText()) === "Connected",
    );
    const devices = await readJson<unknown[]>(
      await fetch(`${vault}/api/v1/browser-pairings`, { headers }),
      "paired device list",
    );
    assert.equal(devices.length, 1);
  });

  it("hides the capture action on an unsupported tab", async () => {
    // With no marketplace fixture installed, Chrome reports the extension tab itself.
    await browser.url(popup);
    await browser.waitUntil(() =>
      browser.execute(
        () => document.querySelector("#unsupported-page")?.checkVisibility() === true,
      ),
    );
    assert.equal(
      await browser.execute(() => document.querySelector("#capture")?.checkVisibility()),
      false,
    );
  });

  it("uploads a manual Printables attachment after optional permission is denied", async () => {
    await withFixture(denyPrintablesPermission, null, async () => {
      await openCapture();
      await browser.$("#capture").click();
      await browser.waitUntil(() =>
        browser.execute(
          () => document.querySelector("#manual-file-panel")?.checkVisibility() === true,
        ),
      );
      const size = await browser.execute(() => {
        const input = document.querySelector<HTMLInputElement>("#manual-file");
        if (!input) throw new Error("Missing file picker");
        const data = new DataTransfer();
        const file = new File(["solid manual\nendsolid manual\n"], "manual.stl", {
          type: "model/stl",
        });
        data.items.add(file);
        input.files = data.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        return file.size;
      });
      assert.equal(await browser.$("#manual-file-name").getText(), "manual.stl");
      await browser.$("#capture").click();
      const saved = await persistedReview();
      assert.equal(saved.manifest.source.provider, "printables");
      assert.equal(saved.manifest.source.source_item_id, "2345");
      assert.deepEqual(
        saved.manifest.files.map(({ name, size }) => ({ name, size })),
        [{ name: "manual.stl", size }],
      );
    });
  });

  it("uses a downloaded model directly from the review", async () => {
    await withFixture(makerWorldFixture, { sourceId: "1239", challenge: true }, async () => {
      await reviewPackages(["selected.3mf"]);
      // Supply the native picker's result at its click boundary. The installed
      // extension owns the review transition, transfer and server receipt.
      const size = await browser.execute(() => {
        const input = document.querySelector<HTMLInputElement>("#manual-file");
        if (!input) throw new Error("Missing file picker");
        const file = new File(["solid cube\nendsolid cube\n"], "downloaded.stl");
        input.addEventListener(
          "click",
          (event) => {
            event.preventDefault();
            event.stopImmediatePropagation();
            const selection = new DataTransfer();
            selection.items.add(file);
            input.files = selection.files;
            input.dispatchEvent(new Event("change", { bubbles: true }));
          },
          { capture: true, once: true },
        );
        return file.size;
      });
      await browser.$("#attach-download").click();
      assert.equal(await browser.$("#manual-file-name").getText(), "downloaded.stl");
      assert.deepEqual(await savedFor("1239"), []);
      await browser.$("#capture").click();
      const saved = await persistedReview();
      assert.equal(saved.manifest.source.source_item_id, "1239");
      try {
        assert.deepEqual(
          saved.manifest.files.map(({ name, size }) => ({ name, size })),
          [{ name: "downloaded.stl", size }],
        );
      } finally {
        // The published servers share a four-capture staging limit per user.
        const dismissed = await fetch(`${vault}/api/v1/inbox/${saved.id}`, {
          method: "DELETE",
          headers,
        });
        assert.equal(dismissed.status, 204, await dismissed.text());
      }
    });
  });

  it("persists a filtered package with its selected gallery", async () => {
    const avif = release === "0.17.1";
    await withFixture(makerWorldFixture, { sourceId: "1234", avif }, async () => {
      await openCapture();
      await browser.$("#capture").click();
      await browser.$("#candidate-list input").waitForExist();
      await browser.$("#file-search").setValue("SELECTED");
      await browser.$("#files-toggle").click();
      await browser.$("#page-done").click();
      const start = proxy.uploads.length;
      await browser.$("#capture").click();
      await assertReview("1234", ["selected.3mf"]);
      if (avif) assert.equal(proxy.uploads.length - start, 2);
    });
  });

  it("offers a manual attachment after a MakerWorld verification challenge", async () => {
    await withFixture(makerWorldFixture, { sourceId: "1235", challenge: true }, async () => {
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
    await withFixture(makerWorldFixture, { sourceId: "1236" }, async () => {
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
    await withFixture(makerWorldFixture, { sourceId: "1238", selectedSize }, async () => {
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
    await withFixture(makerWorldFixture, { sourceId: "1237" }, async () => {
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
