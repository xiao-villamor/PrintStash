/** A grid re-renders its items for its own state; an unchanged card does no work. */
import { describe, expect, it, vi } from "vitest";
import { ModelCard } from "@/components/model-card";
import { renderApp } from "@/test-support/render";
import { aModelListItem } from "@/test-support/factories";
import type { ModelListItem } from "@/types";

describe("ModelCard rendering", () => {
  it("renders again only when its own props change", () => {
    // Rendering reads the Model's id; comparing props for a skipped render does not.
    let reads = 0;
    const base = aModelListItem({ gcode_file_count: 0 });
    const model: ModelListItem = {
      ...base,
      get id() {
        reads += 1;
        return base.id;
      },
    };
    const onEditTags = vi.fn<(model: ModelListItem) => void>();
    function Grid({ tick, selected }: { tick: number; selected: boolean }) {
      return (
        <div data-tick={tick}>
          <ModelCard model={model} selected={selected} onEditTags={onEditTags} />
        </div>
      );
    }
    const app = renderApp(<Grid tick={0} selected={false} />);
    const mounted = reads;
    app.rerender(<Grid tick={1} selected={false} />);
    expect(reads).toBe(mounted);
    app.rerender(<Grid tick={2} selected />);
    expect(reads).toBeGreaterThan(mounted);
  });
});
