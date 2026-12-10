/** The gallery drag context stays stable while the Library re-renders. */
import "@testing-library/jest-dom/vitest";
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { useDraggable } from "@dnd-kit/core";
import { ModelGalleryDrag } from "@/components/model-gallery-drag";

afterEach(cleanup);

function Card({ seen }: { seen: unknown[] }) {
  const { listeners, setNodeRef } = useDraggable({ id: "gallery-model:1" });
  seen.push(listeners);
  return <div ref={setNodeRef} />;
}

describe("ModelGalleryDrag", () => {
  it("keeps each card's drag listeners when the grid re-renders", () => {
    // A card's contents are memoized on these listeners. New ones on every
    // render re-rendered every card whenever the Library did.
    const seen: unknown[] = [];
    const view = render(
      <ModelGalleryDrag onMove={() => undefined}>
        <Card seen={seen} />
      </ModelGalleryDrag>,
    );

    view.rerender(
      <ModelGalleryDrag onMove={() => undefined}>
        <Card seen={seen} />
      </ModelGalleryDrag>,
    );

    expect(seen.length).toBeGreaterThan(1);
    expect(new Set(seen).size).toBe(1);
  });
});
