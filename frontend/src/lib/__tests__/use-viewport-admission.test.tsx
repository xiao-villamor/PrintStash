/** Protected image ownership preserves visible URLs and bounds authorized work. */
import { useLayoutEffect } from "react";
import { LibraryStartupContext } from "@/lib/library-startup-context";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useViewportAdmission, useViewportAssetUrl } from "@/lib/use-viewport-admission";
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

function Admission({ watch, onCommit }: { watch?: boolean; onCommit?: () => void }) {
  useLayoutEffect(() => {
    onCommit?.();
  });
  const { ref, admitted } = useViewportAdmission(watch);
  return (
    <main>
      <div ref={ref} data-testid="card">
        {admitted ? "admitted" : "waiting"}
      </div>
    </main>
  );
}
function renderDuringStartup(watch: boolean) {
  const onCommit = vi.fn<() => void>();
  const preview = <Admission watch={watch} onCommit={onCommit} />;
  function view(complete: boolean) {
    return (
      <LibraryStartupContext.Provider
        value={{ complete, canLoad: () => complete, request: () => {}, settle: () => {} }}
      >
        {preview}
      </LibraryStartupContext.Provider>
    );
  }
  const page = render(view(false));
  expect(onCommit).toHaveBeenCalled();
  return {
    onCommit,
    finish() {
      onCommit.mockClear();
      page.rerender(view(true));
    },
  };
}

describe("useViewportAdmission", () => {
  it("skips startup updates when a preview has nothing to load", () => {
    const preview = renderDuringStartup(false);
    preview.finish();
    expect(preview.onCommit).not.toHaveBeenCalled();
  });

  it("keeps admitted previews settled across startup updates", () => {
    const preview = renderDuringStartup(true);
    const observer = FakeObserver.instances.at(-1)!;
    act(() => observer.enter(screen.getByTestId("card")));
    expect(screen.getByTestId("card")).toHaveTextContent("admitted");
    preview.finish();
    expect(preview.onCommit).not.toHaveBeenCalled();
  });

  it("expands the observation margin for a waiting preview after startup", () => {
    const preview = renderDuringStartup(true);
    const first = FakeObserver.instances.at(-1)!;
    expect(first.options.rootMargin).toBe("0px");
    preview.finish();
    const next = FakeObserver.instances.at(-1)!;
    expect(first.nodes.size).toBe(0);
    expect(next.options.rootMargin).toBe("100% 0px");
    expect(next.nodes.has(screen.getByTestId("card"))).toBe(true);
  });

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
