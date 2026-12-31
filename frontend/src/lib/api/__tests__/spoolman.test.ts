/*
 * Talking to a Spoolman instance the operator configured, through our backend.
 *
 * These are thin calls and the tests are correspondingly thin — method, path,
 * and the one query parameter that changes what comes back. `include_archived`
 * is the case worth naming: archived spools are ones the user retired, and
 * showing them in a picker means offering filament that is gone, while omitting
 * them from an inventory view hides history the user asked for. Same endpoint,
 * two intents, one flag.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getSpoolmanStatus,
  getSpoolmanConsumptionReceipt,
  listSpools,
  chooseSpoolmanReceiptSpool,
  reconcileSpoolmanConsumption,
  syncSpoolmanFilaments,
  testSpoolman,
  updateSpoolman,
} from "@/lib/api/spoolman";

/**
 * Pin the Spoolman API client to the backend router's wire contract: paths,
 * verbs, and bodies. Drift here silently breaks the Spoolman settings card and
 * the spool selectors in the print flows.
 */

function jsonResponse<T>(data: T, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const fetchMock = vi.fn<typeof fetch>();

const status = {
  edit_epoch: "a".repeat(32),
  edit_version: 2,
  enabled: true,
  base_url: "http://spoolman.local:7912",
  has_api_key: false,
  write_enabled: true,
  write_force: false,
  connected: true,
  version: "0.18.0",
  error: null,
  native_hook_detected: false,
};

function lastCall() {
  const [input, init] = fetchMock.mock.calls.at(-1)!;
  return { url: String(input), init: init ?? {} };
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();

  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("getSpoolmanStatus", () => {
  it("GETs the spoolman status", async () => {
    fetchMock.mockResolvedValue(jsonResponse(status));
    const result = await getSpoolmanStatus();
    expect(result).toEqual(status);
    expect(lastCall().url).toBe("/api/v1/spoolman");
  });
});

describe("updateSpoolman", () => {
  it("PUTs the partial config body", async () => {
    fetchMock.mockResolvedValue(jsonResponse(status));
    const body = { base_url: "http://spoolman.local:7912", enabled: true };
    await updateSpoolman(body, { base: { ...status, edit_version: 1 } });
    const { url, init } = lastCall();
    expect(url).toBe("/api/v1/spoolman");
    expect(init).toMatchObject({ method: "PUT" });
    expect(init.body).toBe(JSON.stringify(body));
  });
});

describe("testSpoolman", () => {
  it("POSTs to the test endpoint", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        connected: true,
        version: "0.18.0",
        error: null,
        native_hook_detected: false,
      }),
    );
    const res = await testSpoolman();
    expect(res.connected).toBe(true);
    const { url, init } = lastCall();
    expect(url).toBe("/api/v1/spoolman/test");
    expect(init).toMatchObject({ method: "POST" });
  });
});

describe("listSpools", () => {
  it("GETs the spools inventory", async () => {
    fetchMock.mockResolvedValue(jsonResponse([{ id: 1 }]));
    const result = await listSpools();
    expect(result).toEqual([{ id: 1 }]);
    expect(lastCall().url).toBe("/api/v1/spoolman/spools");
  });

  it("passes include_archived when requested", async () => {
    fetchMock.mockResolvedValue(jsonResponse([]));
    await listSpools(true);
    expect(lastCall().url).toBe("/api/v1/spoolman/spools?include_archived=true");
  });

  it("conditions a catalog read on the confirmed Spoolman settings", async () => {
    fetchMock.mockResolvedValue(jsonResponse([]));

    await listSpools(false, { base: status });

    const headers = new Headers(lastCall().init.headers);
    expect(headers.get("If-Match")).toBe(`"spoolman-settings-e${status.edit_epoch}-v2"`);
  });
});

describe("syncSpoolmanFilaments", () => {
  it("POSTs to the sync endpoint and returns counts", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ created: 2, updated: 1, adopted: 0, unlinked: 0 }));
    const res = await syncSpoolmanFilaments();
    expect(res.created).toBe(2);
    const { url, init } = lastCall();
    expect(url).toBe("/api/v1/spoolman/sync-filaments");
    expect(init).toMatchObject({ method: "POST" });
  });
});

describe("chooseSpoolmanReceiptSpool", () => {
  const base = { edit_epoch: "d".repeat(32), edit_version: 6 };
  const spool = { id: 7, selection_target: "home" };
  const receipt = { ...base, id: 45, edit_version: 7, spool_id: 7 };

  it("sends the spool with its inventory under the receipt's edit tag", async () => {
    fetchMock.mockResolvedValue(jsonResponse(receipt));

    await expect(chooseSpoolmanReceiptSpool(45, spool, { base })).resolves.toEqual(receipt);

    const request = lastCall();
    expect(request.url).toBe("/api/v1/spoolman/consumption-receipts/45/spool");
    expect(new Headers(request.init.headers).get("If-Match")).toBe(
      `"spoolman-consumption-45-e${base.edit_epoch}-v6"`,
    );
    expect(request.init.body).toBe('{"spool_id":7,"spool_selection_target":"home"}');
  });

  it.each([{ id: 46 }, { spool_id: 8 }])("rejects an answer changed by %j", async (mismatch) => {
    fetchMock.mockResolvedValue(jsonResponse({ ...receipt, ...mismatch }));

    await expect(chooseSpoolmanReceiptSpool(45, spool, { base })).rejects.toThrow(
      "Unexpected Spoolman consumption acknowledgement",
    );
  });
});

describe("reconcileSpoolmanConsumption", () => {
  const base = { edit_epoch: "d".repeat(32), edit_version: 6 };
  const receipt = {
    ...base,
    id: 45,
    edit_version: 7,
    state: "reconciled",
    resolution: "adjusted_externally",
  };

  it("uses a receipt-scoped conditional edit tag", async () => {
    fetchMock.mockResolvedValue(jsonResponse(receipt));

    await expect(
      reconcileSpoolmanConsumption(45, "adjusted_externally", { base }),
    ).resolves.toEqual(receipt);

    const request = lastCall();
    expect(request.url).toBe("/api/v1/spoolman/consumption-receipts/45/reconcile");
    const headers = new Headers(request.init.headers);
    expect(headers.get("If-Match")).toBe(`"spoolman-consumption-45-e${base.edit_epoch}-v6"`);
    expect(headers.get("X-PrintStash-Edit-Contract")).toBe("conditional-v1");
    expect(request.init.body).toBe('{"resolution":"adjusted_externally"}');
  });

  it.each([
    [{ edit_epoch: "a".repeat(32) }, "Invalid editing acknowledgement"],
    [{ edit_version: 6 }, "Invalid editing acknowledgement"],
    [{ id: 46 }, "Unexpected Spoolman consumption acknowledgement"],
    [{ state: "needs_review" }, "Unexpected Spoolman consumption acknowledgement"],
    [{ resolution: "already_accounted" }, "Unexpected Spoolman consumption acknowledgement"],
  ] as const)("rejects an acknowledgement changed by %j", async (mismatch, error) => {
    fetchMock.mockResolvedValue(jsonResponse({ ...receipt, ...mismatch }));

    await expect(reconcileSpoolmanConsumption(45, "adjusted_externally", { base })).rejects.toThrow(
      error,
    );
  });

  it("rejects a detail response for a different receipt", async () => {
    fetchMock.mockResolvedValue(jsonResponse(receipt));

    await expect(getSpoolmanConsumptionReceipt(46)).rejects.toThrow(
      "Unexpected Spoolman consumption receipt",
    );
  });
});
