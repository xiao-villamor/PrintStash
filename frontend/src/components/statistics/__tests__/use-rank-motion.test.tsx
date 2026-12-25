/** A reordered ranking moves its rows from where they stood; a new row has nowhere to come from. */
import { render } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useGrowth, useRankGlide } from "@/components/statistics/use-rank-motion";

const animate = vi.fn<(this: Element, frames: Keyframe[]) => { cancel: () => void }>();

function moves() {
  return animate.mock.calls.map(([frames], index) => {
    const element = animate.mock.contexts[index];
    return [element?.textContent, frames[0]?.transform];
  });
}

function Ranking({ rows }: { rows: string[] }) {
  const list = useRankGlide<HTMLOListElement>();
  return (
    <ol ref={list}>
      {rows.map((row) => (
        <li key={row} data-rank={row}>
          {row}
        </li>
      ))}
    </ol>
  );
}

function Bar({ length }: { length: number }) {
  const bar = useRef<HTMLSpanElement>(null);
  useGrowth(bar, length);
  return <span ref={bar}>bar</span>;
}

beforeEach(() => {
  animate.mockReset();
  animate.mockReturnValue({ cancel: () => {} });
  Object.assign(Element.prototype, { animate });
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: false, media: query }));
  vi.stubGlobal(
    "DOMMatrixReadOnly",
    class {
      m11 = 1;
      m42 = 0;
    },
  );
  document.documentElement.style.setProperty("--duration-slow", "300ms");
  vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(
    function (this: HTMLElement) {
      return [...(this.parentElement?.children ?? [])].indexOf(this) * 40;
    },
  );
});

afterEach(() => {
  Reflect.deleteProperty(Element.prototype, "animate");
  document.documentElement.removeAttribute("style");
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("useRankGlide", () => {
  it("moves each reordered row from its last place", () => {
    const { rerender } = render(<Ranking rows={["Voron", "Ender"]} />);
    rerender(<Ranking rows={["Ender", "Voron"]} />);
    expect(moves()).toEqual([
      ["Ender", "translateY(40px)"],
      ["Voron", "translateY(-40px)"],
    ]);
  });

  it("leaves a row that joins the ranking in place", () => {
    const { rerender } = render(<Ranking rows={["Voron"]} />);
    rerender(<Ranking rows={["Voron", "Ender"]} />);
    expect(moves()).toEqual([]);
  });

  it("reorders without movement under reduced motion", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: true, media: query }));
    const { rerender } = render(<Ranking rows={["Voron", "Ender"]} />);
    rerender(<Ranking rows={["Ender", "Voron"]} />);
    expect(moves()).toEqual([]);
  });
});

describe("useGrowth", () => {
  it("grows a bar from its last length", () => {
    const { rerender } = render(<Bar length={0.25} />);
    rerender(<Bar length={0.5} />);
    expect(moves()).toEqual([["bar", "scaleX(0.5)"]]);
  });

  it("leaves an unchanged bar still", () => {
    const { rerender } = render(<Bar length={0.25} />);
    rerender(<Bar length={0.25} />);
    expect(moves()).toEqual([]);
  });
});
