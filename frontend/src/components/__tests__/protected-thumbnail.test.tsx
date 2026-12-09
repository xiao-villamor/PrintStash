/** Protected image ownership preserves visible URLs and bounds authorized work. */
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Cover } from "@/components/multipart-model-presentation";
import { SearchSubjectPreview } from "@/components/search-evidence";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { acquireAssetUrl } from "@/lib/asset-cache";

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", undefined);
  vi.stubGlobal("URL", {
    createObjectURL: () => "blob:decoded",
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
describe("ProtectedThumbnail", () => {
  it("keeps a fallback visible when a fading image cannot decode", async () => {
    render(
      <ProtectedThumbnail
        fade
        path="/failed/fade"
        alt="Failed fade"
        placeholder={<span>Fallback</span>}
      />,
    );
    const image = await screen.findByAltText("Failed fade");
    Object.defineProperty(image, "decode", {
      value: async () => {
        throw new Error("decode failed");
      },
    });
    await act(async () => fireEvent.load(image));
    expect(screen.getByText("Fallback").parentElement).toHaveAttribute(
      "data-library-thumbnail",
      "failed",
    );
    expect(image).not.toBeInTheDocument();
    expect(screen.getByText("Fallback")).toBeVisible();
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("paints cached bytes on mount without waiting for viewport admission", async () => {
    const lease = acquireAssetUrl("/cached/remount");
    await lease.url;
    // An observer that never reports: only the cache can make the image visible.
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    try {
      render(
        <ProtectedThumbnail
          path="/cached/remount"
          alt="Remounted"
          placeholder={<span>Missing</span>}
        />,
      );
      expect(screen.getByAltText("Remounted")).toHaveAttribute("src", "blob:decoded");
      expect(fetch).toHaveBeenCalledOnce();
    } finally {
      lease.release();
    }
  });

  it("waits for admission before downloading an uncached image", () => {
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    render(
      <ProtectedThumbnail
        path="/uncached/offscreen"
        alt="Offscreen"
        placeholder={<span>Missing</span>}
      />,
    );
    expect(screen.queryByAltText("Offscreen")).not.toBeInTheDocument();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("starts an admitted image without another visibility gate", async () => {
    render(
      <ProtectedThumbnail
        path="/admitted/thumbnail"
        alt="Admitted"
        placeholder={<span>Missing</span>}
      />,
    );

    const image = await screen.findByAltText("Admitted");

    expect(image).toHaveAttribute("loading", "eager");
  });

  it("waits for load when early decoding cannot start yet", async () => {
    const decoder = vi
      .fn<() => Promise<void>>()
      .mockRejectedValueOnce(new DOMException("Loading not started", "EncodingError"))
      .mockResolvedValue(undefined);
    const descriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "decode");
    Object.defineProperty(HTMLImageElement.prototype, "decode", {
      configurable: true,
      value: decoder,
    });
    try {
      render(
        <ProtectedThumbnail
          path="/pending/decode"
          alt="Pending"
          placeholder={<span>Missing</span>}
        />,
      );
      const image = await screen.findByAltText("Pending");
      await waitFor(() => expect(decoder).toHaveBeenCalledOnce());
      expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("pending");
      await act(async () => fireEvent.load(image));
      expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("ready");
    } finally {
      if (descriptor) Object.defineProperty(HTMLImageElement.prototype, "decode", descriptor);
      else Reflect.deleteProperty(HTMLImageElement.prototype, "decode");
    }
  });

  it("publishes a decoded cached image without another load event", async () => {
    const decoded = Promise.withResolvers<void>();
    const descriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "decode");
    Object.defineProperty(HTMLImageElement.prototype, "decode", {
      configurable: true,
      value: () => decoded.promise,
    });
    try {
      render(
        <ProtectedThumbnail
          path="/cached/decode"
          alt="Cached"
          placeholder={<span>Missing</span>}
        />,
      );
      const image = await screen.findByAltText("Cached");
      expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("pending");
      await act(async () => decoded.resolve());
      await waitFor(() =>
        expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("ready"),
      );
    } finally {
      if (descriptor) Object.defineProperty(HTMLImageElement.prototype, "decode", descriptor);
      else Reflect.deleteProperty(HTMLImageElement.prototype, "decode");
    }
  });

  /** Decodes a fading image the browser reports as showing or not. */
  async function reveal(shown: boolean) {
    const decoded = Promise.withResolvers<void>();
    // Admits the frame at once; an image reports whether it shows.
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(
          private readonly report: (
            entries: { target: Element; isIntersecting: boolean }[],
          ) => void,
        ) {}
        observe(target: Element) {
          const isIntersecting = target instanceof HTMLImageElement ? shown : true;
          queueMicrotask(() => this.report([{ target, isIntersecting }]));
        }
        unobserve() {}
        disconnect() {}
      },
    );
    render(
      <ProtectedThumbnail
        fade
        path={`/reveal/${shown}`}
        alt="Part"
        placeholder={<span>Missing</span>}
        loadingPlaceholder={<span>Loading</span>}
      />,
    );
    const image = await screen.findByAltText("Part");
    Object.defineProperty(image, "decode", { value: () => decoded.promise });
    const measure = vi.spyOn(image, "getBoundingClientRect");
    expect(image).toHaveClass("opacity-0");
    expect(screen.getByText("Loading")).toBeInTheDocument();
    fireEvent.load(image);
    await act(async () => decoded.resolve());
    await waitFor(() =>
      expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("ready"),
    );
    expect(image).not.toHaveClass("opacity-0");
    // Where the image is comes from the intersection pass, never a forced layout.
    expect(measure).not.toHaveBeenCalled();
    return image;
  }
  it("fades in new bytes decoded on screen, then leaves no cover behind", async () => {
    const image = await reveal(true);
    expect(image).toHaveClass("thumbnail-reveal");
    expect(screen.getByText("Loading")).toBeInTheDocument();
    fireEvent.transitionEnd(image, { propertyName: "opacity" });
    expect(image).not.toHaveClass("thumbnail-reveal");
    expect(screen.queryByText("Loading")).not.toBeInTheDocument();
  });
  it("shows new bytes decoded ahead of the reader without a fade", async () => {
    const image = await reveal(false);
    // A card the reader has not reached keeps no cover and runs no fade.
    expect(image).not.toHaveClass("thumbnail-reveal");
    expect(screen.queryByText("Loading")).not.toBeInTheDocument();
  });
  it("reports an image ready only after decode", async () => {
    const decoded = Promise.withResolvers<void>();
    render(<ProtectedThumbnail path="/thumbnail" alt="Part" placeholder={<span>Missing</span>} />);
    const image = await screen.findByAltText("Part");
    Object.defineProperty(image, "decode", { value: () => decoded.promise });
    expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("pending");
    fireEvent.load(image);
    expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("pending");
    await act(async () => decoded.resolve());
    await waitFor(() =>
      expect(image.parentElement?.getAttribute("data-library-thumbnail")).toBe("ready"),
    );
  });
  it("reports failed protected downloads explicitly", async () => {
    vi.mocked(fetch).mockResolvedValue(new Response("unavailable", { status: 503 }));
    render(
      <ProtectedThumbnail path="/failed/download" alt="Part" placeholder={<span>Missing</span>} />,
    );
    await waitFor(() =>
      expect(
        screen.getByText("Missing").parentElement?.getAttribute("data-library-thumbnail"),
      ).toBe("failed"),
    );
    expect(screen.queryByAltText("Part")).toBeNull();
  });
  it("reports image element failures explicitly", async () => {
    render(
      <ProtectedThumbnail
        path="https://example.test/broken.png"
        alt="Part"
        placeholder={<span>Missing</span>}
      />,
    );
    const image = await screen.findByAltText("Part");
    fireEvent.error(image);
    expect(screen.getByText("Missing").parentElement).toHaveAttribute(
      "data-library-thumbnail",
      "failed",
    );
    expect(image).not.toBeInTheDocument();
  });
  it("keeps missing image semantics", () => {
    render(<ProtectedThumbnail path={null} alt="Part" placeholder={<span>Missing</span>} />);
    expect(screen.getByText("Missing").parentElement?.getAttribute("data-library-thumbnail")).toBe(
      "missing",
    );
    expect(screen.queryByAltText("Part")).toBeNull();
  });
  it("keeps external covers outside authenticated transport", async () => {
    render(
      <ProtectedThumbnail
        path="https://example.test/cover.png"
        alt="Cover"
        placeholder={<span>Missing</span>}
      />,
    );
    const image = await screen.findByAltText("Cover");
    expect(image.getAttribute("src")).toBe("https://example.test/cover.png");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("leases Multipart covers through viewport admission", async () => {
    render(<Cover src="/multipart/cover" alt="Multipart cover" />);
    const image = await screen.findByAltText("Multipart cover");
    expect(image.getAttribute("src")).toBe("blob:decoded");
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("leases Search previews through viewport admission", async () => {
    render(<SearchSubjectPreview path="/search/preview" subjectType="document" />);
    await waitFor(() =>
      expect(document.querySelector("img")?.getAttribute("src")).toBe("blob:decoded"),
    );
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("reports failed decoding explicitly", async () => {
    render(
      <ProtectedThumbnail path="/failed/decode" alt="Failed" placeholder={<span>Missing</span>} />,
    );
    const image = await screen.findByAltText("Failed");
    Object.defineProperty(image, "decode", {
      value: async () => {
        throw new Error("decode failed");
      },
    });
    await act(async () => fireEvent.load(image));
    expect(screen.getByText("Missing").parentElement).toHaveAttribute(
      "data-library-thumbnail",
      "failed",
    );
    expect(image).not.toBeInTheDocument();
  });

  it("ignores a previous URL decode after image reassignment", async () => {
    let next = 0;
    vi.stubGlobal("URL", {
      createObjectURL: () => `blob:switched-${++next}`,
      revokeObjectURL: vi.fn<(url: string) => void>(),
    });
    const old = Promise.withResolvers<void>();
    const page = render(
      <ProtectedThumbnail path="/decode/A" alt="Part" placeholder={<span>Missing</span>} />,
    );
    const first = await screen.findByAltText("Part");
    Object.defineProperty(first, "decode", { value: () => old.promise });
    fireEvent.load(first);
    page.rerender(
      <ProtectedThumbnail path="/decode/B" alt="Part" placeholder={<span>Missing</span>} />,
    );
    await waitFor(() =>
      expect(screen.getByAltText("Part").getAttribute("src")).toBe("blob:switched-2"),
    );
    const current = screen.getByAltText("Part");
    await act(async () => old.resolve());
    expect(current.parentElement?.getAttribute("data-library-thumbnail")).toBe("pending");
    Object.defineProperty(current, "decode", { value: () => Promise.resolve() });
    await act(async () => fireEvent.load(current));
    expect(current.parentElement?.getAttribute("data-library-thumbnail")).toBe("ready");
  });
});
