/** Protected image ownership preserves visible URLs and bounds authorized work. */
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  useFirstSight,
  useViewportAdmission,
  useViewportAssetUrl,
} from "@/lib/use-viewport-admission";
import { LibraryStartupContext } from "@/lib/library-startup-context";
import { retirePrivateSessionScope } from "@/lib/auth-store";

class FakeObserver {
  static instances: FakeObserver[] = [];
  readonly nodes = new Set<Element>();
  constructor(
    readonly callback: (entries: { target: Element; isIntersecting: boolean }[]) => void,
    readonly options: IntersectionObserverInit = {},
  ) {
    FakeObserver.instances.push(this);
  }
  observe(node: Element) {
    this.nodes.add(node);
  }
  unobserve(node: Element) {
    this.nodes.delete(node);
  }
  disconnect() {
    this.nodes.clear();
  }
  enter(node: Element) {
    this.callback([{ target: node, isIntersecting: true }]);
  }
}
function Preview() {
  const { ref, url } = useViewportAssetUrl("/viewport/image");
  return (
    <div ref={ref} data-testid="preview">
      {url}
    </div>
  );
}
beforeEach(() => {
  FakeObserver.instances = [];
  vi.stubGlobal("IntersectionObserver", FakeObserver);
  vi.stubGlobal("URL", {
    createObjectURL: () => "blob:viewport",
    revokeObjectURL: vi.fn<(url: string) => void>(),
  });
  vi.stubGlobal(
    "fetch",
    vi.fn<typeof fetch>(async () => new Response("png")),
  );
});
afterEach(() => {
  cleanup();
  retirePrivateSessionScope();
  vi.unstubAllGlobals();
});
describe("useViewportAssetUrl", () => {
  it("admits an image only near the viewport", async () => {
    render(<Preview />);
    expect(fetch).not.toHaveBeenCalled();
    const node = screen.getByTestId("preview");
    const observer = FakeObserver.instances.at(-1)!;
    expect(observer.nodes.has(node)).toBe(true);
    act(() => observer.enter(node));
    await waitFor(() => expect(node.textContent).toBe("blob:viewport"));
    expect(fetch).toHaveBeenCalledOnce();
    expect(observer.nodes.has(node)).toBe(false);
  });
  it("admits images when intersection observation is unavailable", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    render(<Preview />);
    await waitFor(() => expect(screen.getByTestId("preview").textContent).toBe("blob:viewport"));
  });
  it("unobserves a removed thumbnail", () => {
    const page = render(<Preview />);
    const observer = FakeObserver.instances.at(-1)!;
    page.unmount();
    expect(observer.nodes.size).toBe(0);
    expect(fetch).not.toHaveBeenCalled();
  });
});

function Admission({ watch }: { watch?: boolean }) {
  const { ref, admitted } = useViewportAdmission(watch);
  return (
    <main>
      <div ref={ref} data-testid="card">
        {admitted ? "admitted" : "waiting"}
      </div>
    </main>
  );
}
describe("useViewportAdmission", () => {
  it("measures nearness against the scrolling main, not the clipped window", () => {
    render(<Admission />);
    const observer = FakeObserver.instances.at(-1)!;
    expect(observer.options.root).toBe(document.querySelector("main"));
    expect(observer.nodes.has(screen.getByTestId("card"))).toBe(true);
  });
  it("observes nothing for a consumer with nothing to load", () => {
    const page = render(<Admission watch={false} />);
    expect(FakeObserver.instances.every((observer) => observer.nodes.size === 0)).toBe(true);
    page.rerender(<Admission watch />);
    const observer = FakeObserver.instances.at(-1)!;
    const card = screen.getByTestId("card");
    expect(observer.nodes.has(card)).toBe(true);
    act(() => observer.enter(card));
    expect(card).toHaveTextContent("admitted");
  });
});

function Sighted({ onSight }: { onSight: () => void }) {
  const { ref, admitted } = useViewportAdmission();
  const sight = useFirstSight(onSight);
  return (
    <main>
      <div
        ref={(node) => {
          const admission = ref(node);
          const sighting = sight(node);
          return () => {
            admission?.();
            sighting?.();
          };
        }}
        data-testid="card"
      >
        {admitted ? "admitted" : "waiting"}
      </div>
    </main>
  );
}
describe("useFirstSight", () => {
  it("reports a card's sight with its admission while the opened folder still loads", () => {
    const onSight = vi.fn<() => void>();
    render(
      <LibraryStartupContext.Provider
        value={{ complete: false, canLoad: () => true, request: () => {}, settle: () => {} }}
      >
        <Sighted onSight={onSight} />
      </LibraryStartupContext.Provider>,
    );
    const card = screen.getByTestId("card");
    // During startup admission watches the same margin as sight: one observer.
    const watching = FakeObserver.instances.filter((observer) => observer.nodes.has(card));
    expect(watching).toHaveLength(1);
    act(() => watching[0].enter(card));
    expect(card).toHaveTextContent("admitted");
    expect(onSight).toHaveBeenCalledOnce();
  });
  it("keeps watching for sight after a card is admitted ahead of the reader", () => {
    const onSight = vi.fn<() => void>();
    render(<Sighted onSight={onSight} />);
    const card = screen.getByTestId("card");
    const ahead = FakeObserver.instances.find((o) => o.options.rootMargin === "100% 0px")!;
    act(() => ahead.enter(card));
    expect(card).toHaveTextContent("admitted");
    expect(onSight).not.toHaveBeenCalled();
    const shown = FakeObserver.instances.findLast(
      (o) => o.options.rootMargin === "0px" && o.nodes.has(card),
    )!;
    act(() => shown.enter(card));
    expect(onSight).toHaveBeenCalledOnce();
    expect(shown.nodes.has(card)).toBe(false);
  });
});
