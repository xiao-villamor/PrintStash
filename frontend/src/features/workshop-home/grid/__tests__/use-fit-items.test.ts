/** Home keeps the visible list stable until sidebar motion has finished. */
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { PANE_SETTLED_EVENT } from "@/components/use-collections-pane-motion";
import { useFitItems } from "../use-fit-items";

describe("useFitItems", () => {
  afterEach(() => {
    delete document.documentElement.dataset.paneMoving;
  });

  it("fits incoming rows once the sidebar settles", async () => {
    const box = document.createElement("div");
    box.style.paddingBottom = "0px";
    const list = box.appendChild(document.createElement("ul"));
    const ref = { current: box };
    renderHook(() => useFitItems(ref));
    document.documentElement.dataset.paneMoving = "";

    const row = list.appendChild(document.createElement("li"));
    row.getBoundingClientRect = () => new DOMRect(0, 0, 100, 30);
    await Promise.resolve();

    expect(row.style.display).toBe("");
    delete document.documentElement.dataset.paneMoving;
    window.dispatchEvent(new Event(PANE_SETTLED_EVENT));
    await waitFor(() => expect(row.style.display).toBe("none"));
  });
});
