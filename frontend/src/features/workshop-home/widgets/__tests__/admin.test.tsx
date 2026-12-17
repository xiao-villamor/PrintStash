/**
 * The Storage widget states what PrintStash keeps against the disk, and lists
 * what the kept bytes are for with each use's share, largest first. The Spools
 * widget shows each Spoolman spool as a card, the emptiest first.
 */
import "@testing-library/jest-dom/vitest";
import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { StorageInventoryReport } from "@/lib/api/storage-inventory";
import { SpoolsWidget, StorageWidget } from "@/features/workshop-home/widgets/admin";
import { aSpool, aSpoolmanStatus } from "@/test-support/factories";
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
});

describe("SpoolsWidget", () => {
  function shelf(spools: ReturnType<typeof aSpool>[]) {
    renderApp(<SpoolsWidget />, {
      auth: adminSession({ verified: true }),
      routes: {
        "GET /api/v1/spoolman": json(aSpoolmanStatus()),
        "GET /api/v1/spoolman/spools": json(spools),
      },
    });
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
});
