/** Section handoffs use the app's stationary opacity reveal and its tokens. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { revealContent } from "../content-reveal.ts";

const tokens = `:root {
  --duration-library-enter: 240ms;
  --ease-library-enter: cubic-bezier(0.2, 0.6, 0.35, 1);
  --opacity-content-enter: 0.55;
}`;

let animate: ReturnType<typeof vi.fn>;
let element: HTMLElement;

beforeEach(() => {
  const style = document.createElement("style");
  style.textContent = tokens;
  document.head.replaceChildren(style);
  element = document.createElement("section");
  document.body.replaceChildren(element);
  animate = vi.fn(() => ({ id: "", cancel: vi.fn() }));
  Object.assign(element, { animate, getAnimations: () => [] });
});

afterEach(() => vi.unstubAllGlobals());

describe("revealContent", () => {
  it("fades from the entry opacity over the library timing", () => {
    revealContent(element);
    expect(animate).toHaveBeenCalledWith([{ opacity: 0.55 }, { opacity: 1 }], {
      duration: 240,
      easing: expect.stringMatching(/^cubic-bezier\(0\.2, ?0\.6, ?0\.35, ?1\)$/),
    });
  });

  it("reads the minified token form", () => {
    document.head.querySelector("style")!.textContent =
      ":root { --duration-library-enter: .24s; --ease-library-enter: cubic-bezier(.2, .6, .35, 1); --opacity-content-enter: .55; }";
    revealContent(element);
    expect(animate).toHaveBeenCalledWith([{ opacity: 0.55 }, { opacity: 1 }], {
      duration: 240,
      easing: expect.stringMatching(/^cubic-bezier\(\.2, ?\.6, ?\.35, ?1\)$/),
    });
  });

  it("continues an interrupted reveal from the visible opacity", () => {
    element.style.opacity = "0.8";
    const running = { id: "printstash-content-reveal", cancel: vi.fn() };
    Object.assign(element, { getAnimations: () => [running] });
    revealContent(element);
    expect(running.cancel).toHaveBeenCalled();
    expect(animate.mock.calls[0]?.[0]).toEqual([{ opacity: 0.8 }, { opacity: 1 }]);
  });

  it("does not fade inside content that is already fading", () => {
    const outer = document.createElement("main");
    Object.assign(outer, { getAnimations: () => [{ id: "printstash-content-reveal" }] });
    document.body.replaceChildren(outer);
    outer.append(element);
    revealContent(element);
    expect(animate).not.toHaveBeenCalled();
  });

  it("takes over the fades inside it", () => {
    const inner = { id: "printstash-content-reveal", cancel: vi.fn() };
    const unrelated = { id: "", cancel: vi.fn() };
    Object.assign(element, {
      getAnimations: (options?: GetAnimationsOptions) =>
        options?.subtree ? [inner, unrelated] : [],
    });
    revealContent(element);
    expect(inner.cancel).toHaveBeenCalledOnce();
    expect(unrelated.cancel).not.toHaveBeenCalled();
    expect(animate).toHaveBeenCalledOnce();
  });

  it("does nothing with reduced motion", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("reduce") }));
    revealContent(element);
    expect(animate).not.toHaveBeenCalled();
  });
});
