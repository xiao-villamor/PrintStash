/** The cost report says why prints have no price, and where each missing input is set. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { renderApp } from "@/test-support/render";
import { SetupChecklist } from "../setup";
import { setupSteps, type RecordGap } from "../setup-steps";

const ALL_MEASURED = { n: 4, eligible: 4 };

describe("setupSteps", () => {
  it("counts each print once per missing input, most common first", () => {
    const steps = setupSteps(ALL_MEASURED, [
      ["currency"],
      ["material", "electricity"],
      ["material"],
      [],
    ]);

    expect(steps.map((step) => [step.key, step.count])).toEqual([
      ["material", 2],
      ["currency", 1],
      ["electricity", 1],
    ]);
  });

  it("adds prints without an energy reading after the price inputs", () => {
    const steps = setupSteps({ n: 1, eligible: 4 }, [[]]);

    expect(steps).toEqual([
      expect.objectContaining({ key: "energy", count: 3, href: "/printers" }),
    ]);
  });

  it("keeps material reviews apart from unknown codes", () => {
    const steps = setupSteps(ALL_MEASURED, [["material_review"], ["mystery"]]);

    expect(steps.map((step) => [step.key, step.href])).toEqual([
      ["review", null],
      ["other", null],
    ]);
  });
});

describe("SetupChecklist", () => {
  it("links every missing input to where it is set", () => {
    renderApp(
      <SetupChecklist
        onRecords={vi.fn<(filter: RecordGap) => void>()}
        priced={{ n: 0, eligible: 4 }}
        measured={{ n: 3, eligible: 4 }}
        missing={[["currency"], ["currency"], ["currency"], ["currency"]]}
      />,
    );

    expect(
      screen.getByText(
        "4 prints have no price source: no printer rate or receipt sets their currency.",
      ),
    ).toBeVisible();
    expect(screen.getByRole("link", { name: "Set printer rates" })).toHaveAttribute(
      "href",
      "/profiles?tab=printers",
    );
    expect(screen.getByText("1 print has no energy reading.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Check printer settings" })).toHaveAttribute(
      "href",
      "/printers",
    );
  });

  it("stays out of the way once nothing is missing", () => {
    renderApp(
      <SetupChecklist
        onRecords={vi.fn<(filter: RecordGap) => void>()}
        priced={ALL_MEASURED}
        measured={ALL_MEASURED}
        missing={[[]]}
      />,
    );

    expect(screen.queryByRole("region", { name: "Finish setting up cost reports" })).toBeNull();
  });
});
