/* Opt-in checks against the real provider pages used in the bug report. */

import assert from "node:assert/strict";

import {
  MAKERWORLD_METADATA_FIXTURE_VERSION,
  MAKERWORLD_MAX_RESPONSE_BYTES,
  MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
  requestMakerWorldLinksInMainWorld,
  requestMakerWorldMetadataInMainWorld,
} from "../../makerworld-capture";
import { CaptureFailure } from "../../capture-failure";
import {
  PRINTABLES_GRAPHQL_ENDPOINT,
  PRINTABLES_LINK_MUTATION,
  PRINTABLES_MAX_RESPONSE_BYTES,
  PRINTABLES_METADATA_FIXTURE_VERSION,
  PRINTABLES_METADATA_QUERY,
  printablesLinksFromPage,
  requestPrintablesLinksInMainWorld,
  requestPrintablesMetadataInMainWorld,
  selectedGroups,
  type PrintablesSelectedFile,
} from "../../printables-capture";
import {
  THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
  requestThingiverseFilesInMainWorld,
} from "../../thingiverse-capture";

interface LiveProviderBrowser {
  execute<Result, Argument>(
    script: (argument: Argument) => Result,
    argument: Argument,
  ): Promise<Result>;
  url(destination: string): Promise<void>;
}

declare const browser: LiveProviderBrowser;

const describeLive = process.env.PRINTSTASH_LIVE_PROVIDER_E2E === "1" ? describe : describe.skip;
const itMakerWorldDownload =
  process.env.PRINTSTASH_MAKERWORLD_REQUIRE_DOWNLOAD === "1" ? it : it.skip;
const makerWorldUrl =
  "https://makerworld.com/en/models/1574312-design-headphone-stand-swing-quickprint?from=recommend#profileId-1656140";
const thingiverseUrl = "https://www.thingiverse.com/thing:7398551/files";
// Printables issues download links only to a signed-in visitor (#767).
const signedInPrintables = process.env.PRINTSTASH_PRINTABLES_SIGNED_IN === "1";
const printablesId = "3161";
const printablesUrl = `https://www.printables.com/model/${printablesId}-3d-benchy`;

/** The first STL of the supplied Printables model, as the popup would select it. */
async function printablesSelection(): Promise<PrintablesSelectedFile[]> {
  await browser.url(printablesUrl);
  const result = await browser.execute(requestPrintablesMetadataInMainWorld, {
    endpoint: PRINTABLES_GRAPHQL_ENDPOINT,
    query: PRINTABLES_METADATA_QUERY,
    sourceItemId: printablesId,
    fixtureVersion: PRINTABLES_METADATA_FIXTURE_VERSION,
    maxResponseBytes: PRINTABLES_MAX_RESPONSE_BYTES,
  });
  assert.equal(result.ok, true, `Printables metadata failed with ${result.code ?? "no code"}`);
  const file = result.metadata?.files[0];
  assert.ok(file, "Printables listed no files");
  return [file];
}

describeLive("live provider capture contracts", () => {
  it("reads the supplied MakerWorld package list in Chromium", async () => {
    await browser.url(makerWorldUrl);
    const result = await browser.execute(requestMakerWorldMetadataInMainWorld, {
      endpoint: "https://makerworld.com/api/v1/design-service/design/1574312",
      sourceItemId: "1574312",
      fixtureVersion: MAKERWORLD_METADATA_FIXTURE_VERSION,
      maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
    });

    assert.equal(result.ok, true, `MakerWorld metadata failed with ${result.code ?? "no code"}`);
    assert.ok(result.metadata?.files.some((file) => file.id === "1656140"));
  });

  itMakerWorldDownload(
    "resolves the supplied MakerWorld package in a signed-in Chromium profile",
    async () => {
      await browser.url(makerWorldUrl);
      const result = await browser.execute(requestMakerWorldLinksInMainWorld, {
        endpoint: "https://makerworld.com/api/v1/design-service/instance",
        selectedIds: ["1656140"],
        downloadHosts: MAKERWORLD_ALLOWED_DOWNLOAD_HOSTS,
        maxResponseBytes: MAKERWORLD_MAX_RESPONSE_BYTES,
      });

      assert.equal(
        result.ok,
        true,
        `MakerWorld link resolution failed with ${result.code ?? "no code"}`,
      );
      assert.equal(result.links?.[0]?.id, "1656140");
    },
  );

  it("resolves Printables links in the visitor's session", async () => {
    const selected = await printablesSelection();
    const page = await browser.execute(requestPrintablesLinksInMainWorld, {
      endpoint: PRINTABLES_GRAPHQL_ENDPOINT,
      query: PRINTABLES_LINK_MUTATION,
      sourceItemId: printablesId,
      groups: selectedGroups(selected),
      maxResponseBytes: PRINTABLES_MAX_RESPONSE_BYTES,
    });
    if (signedInPrintables) {
      assert.equal(printablesLinksFromPage(selected, page)[0]?.id, selected[0]?.id);
      return;
    }
    // Signed out, the answer must ask for sign-in, not report a changed response.
    assert.throws(
      () => printablesLinksFromPage(selected, page),
      (error) =>
        error instanceof CaptureFailure &&
        error.providerCode === "auth_required" &&
        error.recovery === "sign_in",
    );
  });

  it("discovers individual files on the supplied Thingiverse page in Chromium", async () => {
    await browser.url(thingiverseUrl);
    const result = await browser.execute(requestThingiverseFilesInMainWorld, {
      sourceItemId: "7398551",
      endpoint: "https://www.thingiverse.com/api/v2/things/7398551/complete",
      maxResponseBytes: THINGIVERSE_MAX_METADATA_RESPONSE_BYTES,
    });

    assert.equal(result.ok, true, `Thingiverse file discovery failed with ${result.code}`);
    assert.deepEqual(result.files?.map((file) => file.filename).sort(), [
      "BlackParts.stl",
      "LightBack.stl",
      "LightFront.stl",
      "Stand.stl",
    ]);
    for (const file of result.files ?? []) {
      assert.match(new URL(file.url).hostname, /^(?:www\.|cdn\.|api\.)?thingiverse\.com$/);
      assert.doesNotMatch(file.url, /\/zip(?:[/?]|$)/);
    }
  });
});
