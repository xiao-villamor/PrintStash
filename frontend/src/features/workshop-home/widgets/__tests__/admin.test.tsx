/**
 * The Storage widget states what PrintStash keeps against the disk, and lists
 * what the kept bytes are for with each use's share, largest first. The Spools
 * widget shows each Spoolman spool as a card, the emptiest first.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { StorageInventoryReport } from "@/lib/api/storage-inventory";
import { SpoolsWidget, StorageWidget } from "@/features/workshop-home/widgets/admin";
import { aLocalSpool, aSpool, aSpoolmanStatus } from "@/test-support/factories";
import { adminSession, json, renderApp } from "@/test-support/render";

const MB = 1024 ** 2;
const GB = 1024 ** 3;

function bucket(lifecycle: string, bytes: number) {
  return { category: "model", lifecycle, count: 1, logical_bytes: bytes, external_bytes: 0 };
}

const report: StorageInventoryReport = {
  inventory: {
    schema_version: 1,
    generated_at: "2026-12-16T00:00:00Z",
    measured_at: null,
    target_ref: "test",
    logical_bytes: 400 * MB,
    external_referenced_bytes: 0,
    unique_owned_bytes: 400 * MB,
    unknown_object_count: 0,
    temporary_bytes: 0,
    backup_bytes: 0,
    measured_provider_bytes: null,
    method: "database ownership census",
    confidence: "known sizes only",
    provider_capacity: {
      status: "measured",
      total_bytes: 100 * GB,
      used_bytes: 60 * GB,
      available_bytes: 40 * GB,
      quota_bytes: null,
      measured_at: null,
      method: "statvfs",
      reliability: "measured",
      error: null,
    },
    latest_audit: null,
    buckets: [bucket("live", 300 * MB), bucket("owned", 100 * MB)],
    volumes: [
      {
        domain_id: "test",
        roles: ["vault"],
        total_bytes: 100 * GB,
        free_bytes: 40 * GB,
        reserved_bytes: 0,
        headroom_bytes: 0,
        status: "available",
        method: "statvfs",
      },
    ],
    locations: [],
  },
  history: [],
  forecast: {
    status: "insufficient_data",
    days_remaining: null,
    bytes_per_day: null,
    sample_count: 0,
    window_days: 0,
    confidence: "insufficient",
    threshold_at: null,
  },
};

describe("StorageWidget", () => {
  it("weighs what PrintStash keeps against the disk, split by use", async () => {
    renderApp(<StorageWidget />, {
      auth: adminSession(),
      routes: { "GET /api/v1/storage/inventory": () => json(report) },
    });
    const widget = await screen.findByRole("region", { name: "Storage" });

    const kept = await within(widget).findByText("kept by PrintStash");
    expect(kept.parentElement).toHaveTextContent(/^400 MBkept by PrintStash$/);
    expect(within(widget).getByText("40 GB free of 100 GB")).toBeVisible();
    expect(within(widget).getByRole("meter", { name: "Disk use" })).toHaveAttribute(
      "aria-valuetext",
      "60 GB of 100 GB used",
    );
    const uses = within(widget).getByRole("list", { name: "Storage by use" });
    expect(
      within(uses)
        .getAllByRole("listitem")
        .map((row) => row.textContent),
    ).toEqual(["Model and print files300 MB75%", "Previews and generated files100 MB25%"]);
  });

  function show(inventory: Partial<StorageInventoryReport["inventory"]>) {
    renderApp(<StorageWidget />, {
      auth: adminSession(),
      routes: {
        "GET /api/v1/storage/inventory": () =>
          json({ ...report, inventory: { ...report.inventory, ...inventory } }),
      },
    });
    return screen.findByRole("region", { name: "Storage" });
  }

  it("warns when the disk accepts no new files", async () => {
    const widget = await show({
      volumes: [{ ...report.inventory.volumes[0], status: "blocked" }],
    });

    expect(await within(widget).findByText("No room for new files")).toBeVisible();
    expect(within(widget).queryByText(/free of/)).toBeNull();
  });

  it("states free space alone when the disk's size is unknown", async () => {
    const widget = await show({
      volumes: [],
      provider_capacity: { ...report.inventory.provider_capacity, total_bytes: null },
    });

    expect(await within(widget).findByText("40 GB free")).toBeVisible();
    expect(within(widget).queryByRole("meter")).toBeNull();
  });

  it("says when nothing is stored yet", async () => {
    const widget = await show({ unique_owned_bytes: 0, buckets: [] });

    expect(await within(widget).findByText("Nothing is stored yet.")).toBeVisible();
  });

  it("reads the figures again after a failure", async () => {
    const app = renderApp(<StorageWidget />, {
      auth: adminSession(),
      routes: { "GET /api/v1/storage/inventory": json({ detail: "unavailable" }, 500) },
    });
    expect(await screen.findByText("Storage figures are unavailable.")).toBeVisible();

    app.route({ "GET /api/v1/storage/inventory": json(report) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("kept by PrintStash")).toBeVisible();
  });
});

describe("SpoolsWidget", () => {
  it("shows active local rolls without contacting Spoolman", async () => {
    const app = renderApp(<SpoolsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/inventory": json({
          source: "local",
          spools: [aLocalSpool(), aLocalSpool({ id: 8, name: "Old PLA", archived: true })],
        }),
      },
    });
    expect(await screen.findByText("Ocean PLA")).toBeVisible();
    expect(screen.queryByText("Old PLA")).not.toBeInTheDocument();
    expect(app.requests().some(({ url }) => url.startsWith("/api/v1/spoolman"))).toBe(false);
  });

  async function shelf(spools: ReturnType<typeof aSpool>[]) {
    renderApp(<SpoolsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/inventory": json({ source: "spoolman", spools: [] }),
        "GET /api/v1/spoolman": json(aSpoolmanStatus()),
        "GET /api/v1/spoolman/spools": json(spools),
      },
    });
    if (spools.length) await screen.findAllByRole("listitem");
    else await screen.findByText("No spools in Spoolman.");
    return screen.findByRole("region", { name: "Spools" });
  }

  it("lists each spool with what is left on it, the emptiest first", async () => {
    const widget = await shelf([
      aSpool({
        id: 1,
        name: "PLA Azul",
        material: "PLA",
        vendor_name: "Acme",
        remaining_weight: 850,
        used_weight: 150,
      }),
      aSpool({
        id: 2,
        name: "PETG Naranja",
        material: "PETG",
        vendor_name: null,
        remaining_weight: 100,
        used_weight: 900,
      }),
    ]);

    const cards = await within(widget).findAllByRole("listitem");
    expect(cards.map((card) => card.textContent)).toEqual([
      "PETG NaranjaPETG100g10%",
      "PLA AzulPLA · Acme850g85%",
    ]);
    // A spool running low says so in its frame.
    expect(cards[0]).toHaveClass("border-warning/60");
    expect(cards[1]).not.toHaveClass("border-warning/60");
  });

  it("keeps a spool of unknown fill last without a percentage", async () => {
    const widget = await shelf([
      aSpool({
        id: 1,
        name: "Unweighed",
        material: null,
        vendor_name: null,
        remaining_weight: null,
      }),
      aSpool({ id: 2, name: null, filament_name: "PLA Red", remaining_weight: 800 }),
    ]);

    const cards = await within(widget).findAllByRole("listitem");
    expect(cards[0]).toHaveTextContent(/^PLA Red/);
    expect(cards[1]).toHaveTextContent(/^Unweighed/);
    expect(cards[1]).not.toHaveTextContent("%");
  });

  it("says when Spoolman holds no spools", async () => {
    const widget = await shelf([]);

    expect(await within(widget).findByText("No spools in Spoolman.")).toBeVisible();
  });

  it("points to Settings when Spoolman is not connected", async () => {
    const { requests } = renderApp(<SpoolsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/inventory": json({ source: "spoolman", spools: [] }),
        "GET /api/v1/spoolman": json(aSpoolmanStatus({ enabled: false, base_url: null })),
      },
    });

    expect(
      await screen.findByText("Connect Spoolman in Settings to see your spools here."),
    ).toBeVisible();
    expect(requests().some(({ url }) => url.startsWith("/api/v1/spoolman/spools"))).toBe(false);
  });

  it("offers a retry when the Spoolman settings cannot be read", async () => {
    const app = renderApp(<SpoolsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/inventory": json({ source: "spoolman", spools: [] }),
        "GET /api/v1/spoolman": json({ detail: "unavailable" }, 500),
      },
    });
    expect(await screen.findByText("Spools are unavailable.")).toBeVisible();

    app.route({
      "GET /api/v1/inventory": json({ source: "spoolman", spools: [] }),
      "GET /api/v1/spoolman": json(aSpoolmanStatus()),
      "GET /api/v1/spoolman/spools": json([aSpool({ name: "PLA Azul" })]),
    });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("PLA Azul")).toBeVisible();
  });
});
