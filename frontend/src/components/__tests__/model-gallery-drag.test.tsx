/** The gallery drag context stays stable while the Library re-renders. */
import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { useDraggable, useDroppable } from "@dnd-kit/core";
import { setLocale } from "@/lib/locale";
import { ModelGalleryDrag } from "@/components/model-gallery-drag";

afterEach(cleanup);

function Card({ seen }: { seen: unknown[] }) {
  const { attributes, listeners, setNodeRef } = useDraggable({ id: "gallery-model:1" });
  seen.push(listeners);
  return (
    <button ref={setNodeRef} {...attributes} {...listeners}>
      Model
    </button>
  );
}

function Collection() {
  const { setNodeRef } = useDroppable({ id: "gallery-collection:1" });
  return (
    <div
      ref={(node) => {
        if (node) node.getBoundingClientRect = () => new DOMRect(0, 100, 100, 20);
        setNodeRef(node);
      }}
    >
      Collection
    </div>
  );
}

describe("ModelGalleryDrag", () => {
  it("updates the model drag instructions after a language switch", () => {
    render(
      <ModelGalleryDrag onMove={() => {}}>
        <Card seen={[]} />
      </ModelGalleryDrag>,
    );

    act(() => setLocale("zh-CN"));

    expect(screen.getByRole("button", { name: "Model" })).toHaveAccessibleDescription(
      "将此项目拖到合集中即可移动。",
    );
  });

  it.each([
    { event: "start", message: "Du ziehst das Element." },
    { event: "hover", message: "Das Element ist über einer Sammlung." },
    { event: "leave", message: "Das Element ist außerhalb einer Sammlung." },
    { event: "drop", message: "Du hast das Element über einer Sammlung losgelassen." },
    { event: "release", message: "Du hast das Element außerhalb einer Sammlung losgelassen." },
    { event: "cancel", message: "Ziehen abgebrochen." },
  ])("announces gallery drag $event in the selected language", async ({ event, message }) => {
    render(
      <ModelGalleryDrag onMove={() => {}}>
        <Card seen={[]} />
        <Collection />
      </ModelGalleryDrag>,
    );
    act(() => setLocale("de"));
    const source = screen.getByRole("button", { name: "Model" });
    fireEvent.mouseDown(source, { button: 0, buttons: 1, clientX: 10, clientY: 10 });
    fireEvent.mouseMove(document, { buttons: 1, clientX: 20, clientY: 10 });
    try {
      if (event === "hover" || event === "leave" || event === "drop") {
        fireEvent.mouseMove(document, { buttons: 1, clientX: 20, clientY: 110 });
      }
      if (event === "leave") {
        fireEvent.mouseMove(document, { buttons: 1, clientX: 20, clientY: 10 });
      }
      if (event === "drop" || event === "release") {
        fireEvent.mouseUp(document, { button: 0 });
      } else if (event === "cancel") {
        fireEvent.keyDown(document, { code: "Escape", key: "Escape" });
      }

      expect(screen.getByText(message)).toHaveAttribute("aria-live", "assertive");
    } finally {
      await act(async () => {
        fireEvent.mouseUp(document, { button: 0 });
      });
    }
  });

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
