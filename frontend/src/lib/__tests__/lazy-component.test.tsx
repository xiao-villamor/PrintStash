/**
 * Lost chunks are handed to the page's recovery, which waits for the server and
 * counts reloads. A chunk it takes stays pending; one it declines or gives up on
 * reaches the error boundary, and an unrelated failure is never handed over. An
 * on-screen control keeps its loaded code and learns of a failure instead.
 */
import { Suspense } from "react";
import { renderHook, waitFor } from "@testing-library/react";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  lazyImport,
  onDemand,
  recoverRouteChunk,
  useOnDemand,
  warmImport,
  type OnDemand,
} from "@/lib/lazy-component";

const lost = vi.fn<(event: Event) => void>();
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

function render(Component: ReturnType<typeof lazyImport>) {
  return renderToString(
    <Suspense fallback="loading">
      <Component />
    </Suspense>,
  );
}

beforeEach(() => {
  lost.mockReset();
  globalThis.addEventListener("printstash:code-lost", lost);
});
afterEach(() => {
  globalThis.removeEventListener("printstash:code-lost", lost);
});

describe("lazy chunk recovery", () => {
  it("keeps a lost chunk pending while the page recovers it", async () => {
    lost.mockImplementation((event) => event.preventDefault());
    const Component = lazyImport(() => Promise.reject(new Error("missing chunk")));

    render(Component);
    await settle();

    expect(lost).toHaveBeenCalledOnce();
    expect(render(Component)).toContain("loading");
    expect(render(Component)).not.toContain("missing chunk");
  });

  it("surfaces a chunk the page declines to recover", async () => {
    const Component = lazyImport(() => Promise.reject(new Error("missing chunk")));

    render(Component);
    await settle();

    expect(render(Component)).toContain("missing chunk");
  });

  it("surfaces a chunk the page gives up on", async () => {
    lost.mockImplementation((event) => event.preventDefault());
    const Component = lazyImport(() => Promise.reject(new Error("missing chunk")));
    render(Component);
    await settle();

    globalThis.dispatchEvent(new Event("printstash:code-abandoned"));
    await settle();

    expect(render(Component)).toContain("missing chunk");
  });

  it("renders a chunk that loads without asking for recovery", async () => {
    const Component = lazyImport(async () => ({ default: () => <span>usable form</span> }));

    render(Component);
    await settle();

    expect(render(Component)).toContain("usable form");
    expect(lost).not.toHaveBeenCalled();
  });
});

describe("recoverRouteChunk", () => {
  it.each([
    { label: "Chromium", message: "Failed to fetch dynamically imported module: /assets/route.js" },
    { label: "Safari", message: "Importing a module script failed." },
    { label: "Firefox", message: "error loading dynamically imported module" },
    { label: "a lost stylesheet", message: "Unable to preload CSS for /assets/route.css" },
  ])("hands over a missing automatic route chunk: $label", ({ message }) => {
    recoverRouteChunk(new TypeError(message));

    expect(lost).toHaveBeenCalledOnce();
  });

  it("leaves a screen render error to the route error boundary", () => {
    recoverRouteChunk(new Error("invalid model response"));

    expect(lost).not.toHaveBeenCalled();
  });
});

describe("useOnDemand", () => {
  const status = (code: OnDemand<string>) =>
    renderHook(() => {
      const state = useOnDemand(code);
      return state.status === "ready" ? state.module : state.status;
    }).result;

  it("reports the code once it arrives", async () => {
    const result = status(onDemand(async () => "results"));
    expect(result.current).toBe("pending");
    await waitFor(() => expect(result.current).toBe("results"));
  });
  it("starts with code that was loaded early", async () => {
    const code = onDemand(async () => "results");
    await code.load();
    expect(status(code).current).toBe("results");
  });
  it("fetches loaded code once", async () => {
    const factory = vi.fn<() => Promise<string>>(async () => "results");
    const code = onDemand(factory);
    await code.load();
    await code.load();
    expect(factory).toHaveBeenCalledTimes(1);
  });
  it("reports a failure", async () => {
    const result = status(onDemand<string>(() => Promise.reject(new Error("missing chunk"))));
    await waitFor(() => expect(result.current).toBe("failed"));
  });
  it("asks again when the control opens after a failed early load", async () => {
    const factory = vi.fn<() => Promise<string>>();
    factory.mockRejectedValueOnce(new Error("missing chunk")).mockResolvedValue("results");
    const code = onDemand(factory);
    warmImport(code.load);
    await vi.waitFor(() => expect(factory).toHaveBeenCalledTimes(1));
    const result = status(code);
    await waitFor(() => expect(result.current).toBe("results"));
  });
});
