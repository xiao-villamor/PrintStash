/** The picked models above the multipart browser: each is removable, and the count is plain text. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { MultipartPartsSummary } from "@/components/multipart-parts-summary";
import { aModelListItem } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";
import type { ModelListItem } from "@/types";

function setup(models: ModelListItem[], disabled = false) {
  const onRemove = vi.fn<(modelId: number) => void>();
  renderApp(
    <MultipartPartsSummary models={models} limit={100} disabled={disabled} onRemove={onRemove} />,
  );
  return { onRemove };
}

function GrowingSummary() {
  const [models, setModels] = useState([aModelListItem({ id: 1, name: "Base" })]);
  return (
    <>
      <button
        type="button"
        onClick={() => setModels([...models, aModelListItem({ id: 2, name: "Lid" })])}
      >
        Add Lid
      </button>
      <MultipartPartsSummary
        models={models}
        limit={100}
        disabled={false}
        onRemove={(id) => setModels(models.filter((model) => model.id !== id))}
      />
    </>
  );
}

function renderGrowingSummary() {
  renderApp(<GrowingSummary />);
}

describe("MultipartPartsSummary", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("prompts to pick models when none are chosen", () => {
    setup([]);
    expect(screen.getByRole("heading", { name: "Parts in this set" })).toBeVisible();
    expect(screen.getByText("0 of 100")).toBeVisible();
    expect(screen.getByText("No parts yet. Pick models below.")).toBeVisible();
  });

  it("lists each model with its folder, falling back to No collection", () => {
    setup([
      aModelListItem({ id: 1, name: "Base", collection_label: "Workshop/Brackets" }),
      aModelListItem({ id: 2, name: "Lid", collection_label: null }),
    ]);
    expect(screen.getByText("2 of 100")).toBeVisible();
    expect(screen.getByText("Base")).toBeVisible();
    expect(screen.getByText("Workshop/Brackets")).toBeVisible();
    expect(screen.getByText("Lid")).toBeVisible();
    expect(screen.getByText("No collection")).toBeVisible();
  });

  it("removes the model whose button was pressed", async () => {
    const { onRemove } = setup([
      aModelListItem({ id: 1, name: "Base" }),
      aModelListItem({ id: 2, name: "Lid" }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Remove Lid" }));
    expect(onRemove).toHaveBeenCalledExactlyOnceWith(2);
  });

  it("locks the remove buttons while the set is being created", () => {
    setup([aModelListItem({ id: 1, name: "Base" })], true);
    expect(screen.getByRole("button", { name: "Remove Base" })).toBeDisabled();
  });

  it("moves the row to a part when it is added", async () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(900);
    renderGrowingSummary();
    const row = screen.getByRole("list");
    row.scrollLeft = 0;
    await userEvent.click(screen.getByRole("button", { name: "Add Lid" }));
    expect(row.scrollLeft).toBe(900);
  });

  it("leaves the row where it is when a part is removed", async () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(900);
    renderGrowingSummary();
    await userEvent.click(screen.getByRole("button", { name: "Add Lid" }));
    const row = screen.getByRole("list");
    row.scrollLeft = 120;
    await userEvent.click(screen.getByRole("button", { name: "Remove Base" }));
    expect(screen.queryByText("Base")).not.toBeInTheDocument();
    expect(row.scrollLeft).toBe(120);
  });
});
