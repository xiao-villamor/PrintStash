/*
 * A link to one revision, as search results give for a match in a past one.
 *
 * The link only looks. The revision it names is the one inspected, in whichever
 * Design Version holds it, and the recommended revision stays as it was.
 */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ModelDetail } from "@/components/model-detail";
import { queryKeys } from "@/lib/query-client";
import { aCollection, aModel, aRevision } from "@/test-support/factories";
import { collectionTreeRoutes } from "@/test-support/collection-tree";
import { json, renderApp } from "@/test-support/render";
import { similarityStatus } from "@/test-support/similarity";

const past = aRevision({
  id: 31,
  version: 1,
  gcode_revision_number: 1,
  original_filename: "slow.gcode",
  design_version_id: 10,
  is_recommended: false,
});
const current = aRevision({
  id: 32,
  version: 2,
  gcode_revision_number: 2,
  original_filename: "fast.gcode",
  design_version_id: 10,
  is_recommended: true,
});
const model = aModel({
  name: "Bracket",
  files: [past, current],
  active_design_version_id: 10,
  design_version_count: 1,
});

function open(at: string) {
  return renderApp(<ModelDetail model={model} />, {
    at,
    seed: [
      [queryKeys.tags, []],
      [queryKeys.printers, []],
    ],
    routes: {
      "GET /api/v1/models/1/design-versions": json({
        model_id: 1,
        active_design_version_id: 10,
        total: 0,
        items: [],
        next_before: null,
      }),
      "GET /api/v1/models/1": json(model),
      "GET /api/v1/models/1/print-jobs": json([]),
      "GET /api/v1/models/1/related-profiles": json({ items: [], has_more: false }),
      "GET /api/v1/models/1/artifact-outcomes": json([]),
      "GET /api/v1/models/1/printer-files": json([]),
      "GET /api/v1/models/1/provenance": json({ edit_version: 1, sources: [] }),
      "GET /api/v1/printers": json([]),
      ...collectionTreeRoutes([aCollection()]),
      "GET /api/v1/tags": json([]),
      "GET /api/v1/similarity/status": json(similarityStatus()),
      "GET /api/v1/similarity/candidates": json({ items: [], next_cursor: null }),
    },
  });
}

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  window.localStorage.clear();
});
afterEach(() => vi.unstubAllGlobals());

function row(number: number) {
  return screen.findByRole("button", { name: new RegExp(`Rev ${number}\\b`), pressed: true });
}

describe("A link to one revision", () => {
  it("inspects the revision it names", async () => {
    open("/models/1?tab=revisions&revision=31");
    expect(await row(1)).toBeVisible();
  });

  it("leaves the recommended revision as it was", async () => {
    const app = open("/models/1?tab=revisions&revision=31");
    await row(1);
    expect(
      [...app.requestsWithMethod("PATCH"), ...app.requestsWithMethod("PUT")].map(({ url }) => url),
    ).toEqual([]);
  });

  it("lets another revision be chosen afterwards", async () => {
    const user = userEvent.setup();
    open("/models/1?tab=revisions&revision=31");
    await row(1);
    await user.click(screen.getByRole("button", { name: /Rev 2\b/ }));
    expect(await row(2)).toBeVisible();
  });

  it.each(["999", "x"])("shows the recommended revision for an unknown one (%s)", async (id) => {
    open(`/models/1?tab=revisions&revision=${id}`);
    expect(await row(2)).toBeVisible();
  });
});
