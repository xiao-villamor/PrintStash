/** The photo of a print arrives seconds after its end; the page shows it without a reload. */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useFinishPhotoArrival, usePrinterResources } from "../../queries";
import { aPrinter, aPrintJob } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

function Photo({ photographsFinish }: { photographsFinish: boolean }) {
  const { jobs } = usePrinterResources(4, undefined, null);
  useFinishPhotoArrival(4, photographsFinish);
  return <output aria-label="Photo">{jobs.map((job) => job.finish_photo_id ?? "none")}</output>;
}

async function openAfterPrint({
  photographsFinish,
  endedSecondsAgo,
}: {
  photographsFinish: boolean;
  endedSecondsAgo: number;
}) {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: new Date("2026-12-28T10:00:00Z") });
  let finish_photo_id: number | null = null;
  const finished_at = new Date(Date.now() - endedSecondsAgo * 1000).toISOString();
  const app = renderApp(<Photo photographsFinish={photographsFinish} />, {
    routes: {
      "GET /api/v1/printers/4": json(aPrinter({ id: 4 })),
      "GET /api/v1/printers/4/files": json([]),
      "GET /api/v1/printers/4/jobs": () =>
        json([aPrintJob({ state: "completed", finished_at, finish_photo_id })]),
    },
  });
  const photo = await screen.findByRole("status", { name: "Photo" });
  await waitFor(() => expect(photo).toHaveTextContent("none"));
  finish_photo_id = 12;
  const reads = () => app.requests().filter(({ url }) => url.includes("/jobs")).length;
  return { photo, reads };
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("the photo of a print that just ended", () => {
  it("appears once it was taken", async () => {
    const { photo, reads } = await openAfterPrint({ photographsFinish: true, endedSecondsAgo: 2 });

    await act(() => vi.advanceTimersByTimeAsync(3_100));
    expect(photo).toHaveTextContent("12");

    const settled = reads();
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(reads()).toBe(settled);
  });

  it.each([
    { reason: "the printer takes no photos", photographsFinish: false, endedSecondsAgo: 2 },
    { reason: "the print ended long ago", photographsFinish: true, endedSecondsAgo: 300 },
  ])("is not waited for when $reason", async ({ photographsFinish, endedSecondsAgo }) => {
    const { reads } = await openAfterPrint({ photographsFinish, endedSecondsAgo });
    const first = reads();

    await act(() => vi.advanceTimersByTimeAsync(20_000));

    expect(reads()).toBe(first);
  });
});
