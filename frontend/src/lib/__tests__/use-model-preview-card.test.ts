/** Moving between a card's image and its overlaid controls is one continuous hover. */
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useModelPreviewCard } from "@/lib/use-model-preview-card";
import { NO_PREVIEWS, type ArtifactPreviews } from "@/types/previews";

const previews: ArtifactPreviews = {
  kind: "artifact",
  cover_camera: "unknown",
  file_id: 3,
  state: "ready",
  reason: null,
  published: {
    profile: "orbit",
    manifest_url: "/m",
    views: [
      { id: "orbit-0", role: "orbit", url: "/m/orbit-0" },
      { id: "orbit-1", role: "orbit", url: "/m/orbit-1" },
    ],
  },
};

function card() {
  document.body.innerHTML = `
    <article id="card">
      <a href="/models/1"><div data-model-preview="Bracket"><img alt="Bracket" /></div></a>
      <div data-model-preview-controls="Bracket"><button>Next</button></div>
      <h2>Bracket</h2>
    </article>
    <article id="other"><div data-model-preview="Other"></div></article>`;
  const query = (selector: string) => document.querySelector(selector)!;
  return {
    frame: query("#card [data-model-preview]"),
    arrow: query("#card button"),
    title: query("#card h2"),
    otherFrame: query("#other [data-model-preview]"),
    article: query("#card"),
  };
}
function pointer(from: Element, to: Element | null) {
  return { currentTarget: from, relatedTarget: to };
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: true, media: query }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

const sourceImages = [0, 1, 2].map((position) => ({
  id: `source-${position + 1}` as const,
  role: "source" as const,
  source_id: 1,
  position,
  provider: "printables",
  url: `/gallery/${position}`,
}));

describe("useModelPreviewCard", () => {
  it("includes saved source images before generated views", () => {
    const hook = renderHook(() =>
      useModelPreviewCard("/cover", { ...previews, source_images: sourceImages }),
    );
    expect(hook.result.current[1].views.map((image) => image.url)).toEqual([
      "/gallery/0",
      "/gallery/1",
      "/gallery/2",
      "/m/orbit-0",
      "/m/orbit-1",
    ]);
  });

  it("keeps each photo once when rotating around an orbit cover", () => {
    const hook = renderHook(() =>
      useModelPreviewCard("/m/orbit-1", {
        ...previews,
        source_images: sourceImages,
        archive_images: [{ file_id: 3, url: "/archive", image_kind: "photo", plate: null }],
      }),
    );
    expect(hook.result.current[1].preview.navigationViews.map(({ id }) => id)).toEqual([
      "cover",
      "source-1",
      "source-2",
      "source-3",
      "orbit-0",
      "archive-0",
    ]);
  });

  it("selects the first saved photo without a mesh or cover", () => {
    const hook = renderHook(() =>
      useModelPreviewCard(null, { ...NO_PREVIEWS, source_images: sourceImages }),
    );
    expect(hook.result.current[1].preview.selected).toBe("source-1");
  });

  it("lists only published views", () => {
    const empty = renderHook(() => useModelPreviewCard("/cover", NO_PREVIEWS));
    expect(empty.result.current[1].views).toEqual([]);
    const ready = renderHook(() => useModelPreviewCard("/cover", previews));
    expect(ready.result.current[1].views.map((view) => view.id)).toEqual(["orbit-0", "orbit-1"]);
  });

  it("keeps the hover while the pointer moves onto the card's controls", () => {
    const { frame, arrow } = card();
    const hook = renderHook(() => useModelPreviewCard("/cover", previews));
    act(() => hook.result.current[1].enter({ currentTarget: frame }));
    act(() => hook.result.current[1].leave(pointer(frame, arrow)));
    expect(hook.result.current[1].hovered).toBe(true);
  });

  it.each([
    ["the card's text", "title"],
    ["another card", "otherFrame"],
    ["outside the page", null],
  ] as const)("ends the hover when the pointer moves to %s", (_, target) => {
    const elements = card();
    const hook = renderHook(() => useModelPreviewCard("/cover", previews));
    act(() => hook.result.current[1].enter({ currentTarget: elements.frame }));
    act(() =>
      hook.result.current[1].leave(
        pointer(elements.arrow, target === null ? null : elements[target]),
      ),
    );
    expect(hook.result.current[1].hovered).toBe(false);
  });

  it("leaves a card the grid scrolls under a still pointer unhovered", () => {
    const { frame, article } = card();
    article.setAttribute("data-passing", "");
    const hook = renderHook(() => useModelPreviewCard("/cover", previews));
    act(() => hook.result.current[1].enter({ currentTarget: frame }));
    expect(hook.result.current[1].hovered).toBe(false);
  });

  it("hovers on the pointer's first movement once the grid is still", () => {
    const { frame, article } = card();
    article.setAttribute("data-passing", "");
    const hook = renderHook(() => useModelPreviewCard("/cover", previews));
    act(() => hook.result.current[1].enter({ currentTarget: frame }));
    article.removeAttribute("data-passing");
    act(() => hook.result.current[1].enter({ currentTarget: frame }));
    expect(hook.result.current[1].hovered).toBe(true);
  });

  it("opens the gallery on request", () => {
    const hook = renderHook(() => useModelPreviewCard("/cover", previews));
    act(() => hook.result.current[1].setOpen(true));
    expect(hook.result.current[1].open).toBe(true);
  });
});

describe("useModelPreviewCard admission", () => {
  class Observer {
    static observed = new Set<Element>();
    observe(node: Element) {
      Observer.observed.add(node);
    }
    unobserve(node: Element) {
      Observer.observed.delete(node);
    }
    disconnect() {}
  }
  function frameFor(cover: string | null) {
    const frame = document.createElement("div");
    document.body.append(frame);
    const hook = renderHook(() => {
      const [ref, state] = useModelPreviewCard(cover, previews);
      return { ref, state };
    });
    act(() => {
      hook.result.current.ref(frame);
    });
    return { frame, hook };
  }
  beforeEach(() => {
    Observer.observed = new Set();
    vi.stubGlobal("IntersectionObserver", Observer);
  });

  it("leaves a card that shows its cover unobserved", () => {
    const { frame } = frameFor("/cover");
    // A scrolled grid mounts many of these; none renders again for admission.
    expect(Observer.observed.has(frame)).toBe(false);
  });
  it("observes a card whose first image is a generated view", () => {
    const { frame, hook } = frameFor(null);
    act(() => {
      hook.result.current.ref(frame);
    });
    expect(Observer.observed.has(frame)).toBe(true);
  });
});
