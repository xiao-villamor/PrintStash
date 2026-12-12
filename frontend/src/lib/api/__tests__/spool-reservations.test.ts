/** Keep the reservation reads scoped and bind every administrative edit to its reported tag. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  decideReservationJob,
  getReservationQueue,
  previewReservation,
  resolveReservationAccounting,
  updateReservationMargin,
} from "@/lib/api/spool-reservations";

const fetchMock = vi.fn<typeof fetch>();
const prefix = "/api/v1/spoolman/reservations";
const etag = '"spool-reservation-job-8-e123-v2"';

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => new Response(JSON.stringify({ etag })));
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

function request() {
  const [url, init] = fetchMock.mock.calls[0]!;
  return { url, init, headers: new Headers(init?.headers) };
}

describe("Spoolman reservation API", () => {
  it("encodes queue review scope", async () => {
    await getReservationQueue({ job_id: 8, printer_id: 2, limit: 25, offset: 0 });
    expect(request().url).toBe(`${prefix}/queue?job_id=8&printer_id=2&limit=25&offset=0`);
    expect(request().init?.cache).toBe("no-store");
  });

  it("posts the exact forecast without using browser cache", async () => {
    const input = {
      mode: "queue" as const,
      file_id: 42,
      plate_index: 2,
      printer_id: 9,
      strategy: "manual" as const,
      quantity: 2,
      spool_id: 12,
      spool_selection_target: "proof",
    };
    await previewReservation(input);
    expect(request()).toMatchObject({
      url: `${prefix}/preview`,
      init: { method: "POST", cache: "no-store", body: JSON.stringify(input) },
    });
  });

  it.each([
    {
      path: "/margin",
      method: "PUT",
      body: { margin_g: "2.50" },
      call: (signal: AbortSignal) => updateReservationMargin("2.50", { etag, signal }),
    },
    {
      path: "/queue/8/decision",
      method: "POST",
      body: { action: "release" },
      call: (signal: AbortSignal) =>
        decideReservationJob(8, { action: "release" }, { etag, signal }),
    },
    {
      path: "/attempts/19/accounting",
      method: "POST",
      body: { spools: [{ spool_id: 12, resolution: "adjusted_externally" }] },
      call: (signal: AbortSignal) =>
        resolveReservationAccounting(
          19,
          { spools: [{ spool_id: 12, resolution: "adjusted_externally" }] },
          { etag, signal },
        ),
    },
  ])("sends a conditional write to $path", async ({ path, method, body, call }) => {
    await call(new AbortController().signal);
    expect(request()).toMatchObject({
      url: `${prefix}${path}`,
      init: { method, body: JSON.stringify(body) },
    });
    expect(request().headers.get("If-Match")).toBe(etag);
    expect(request().init?.signal).toBeInstanceOf(AbortSignal);
  });

  it("exposes a stale write without replaying it", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ detail: "spool_reservation_version_changed" }), {
        status: 412,
      }),
    );
    await expect(decideReservationJob(8, { action: "release" }, { etag })).rejects.toMatchObject({
      status: 412,
    });
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});
