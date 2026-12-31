/** Cards on screen share one revision read, and never read for cards nobody has seen. */
import { useState } from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { aCardRevision } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import { LibraryStartupContext } from "@/lib/library-startup-context";
import { refreshCardRevisions, useCardRevision } from "../card-revisions";

const READ = "GET /api/v1/models/browse/card-revisions";

function requested(url: string): number[] {
  return new URL(url, "http://printstash.test").searchParams.getAll("model_id").map(Number);
}
const answered = (url: string) =>
  json({
    items: requested(url).map((id) =>
      aCardRevision({ model_id: id, file_id: id, original_filename: `${id}.gcode` }),
    ),
  });

function Card({ id = 1 }: { id?: number }) {
  const { ref, revision } = useCardRevision(id);
  const text = revision === undefined ? "Pending" : (revision?.original_filename ?? "None");
  return (
    <div ref={ref} aria-label={`Card ${id}`}>
      {text}
    </div>
  );
}
const cards = (count: number) =>
  Array.from({ length: count }, (_, index) => <Card key={index} id={index + 1} />);
const settled = () => act(() => new Promise((resolve) => setTimeout(resolve, 120)));

afterEach(() => vi.unstubAllGlobals());

describe("useCardRevision", () => {
  it("does not read a card before it is near the viewport", async () => {
    let enter: (node: Element) => void = () => {};
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(callback: (entries: { target: Element; isIntersecting: boolean }[]) => void) {
          enter = (node) => callback([{ target: node, isIntersecting: true }]);
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const app = renderApp(<>{cards(2)}</>, { routes: { [READ]: answered } });
    await settled();
    expect(app.requests()).toEqual([]);

    act(() => enter(screen.getByLabelText("Card 1")));

    await screen.findByText("1.gcode");
    expect(app.requests().map(({ url }) => requested(url))).toEqual([[1]]);
    expect(screen.getByLabelText("Card 2").textContent).toBe("Pending");
  });

  it("waits for the first screen's previews", async () => {
    const app = renderApp(
      <LibraryStartupContext.Provider
        value={{ complete: false, canLoad: () => false, request: () => {}, settle: () => {} }}
      >
        <Card />
      </LibraryStartupContext.Provider>,
      { routes: { [READ]: answered } },
    );
    await settled();

    expect(app.requests()).toEqual([]);
  });

  it.each([
    { count: 100, batches: [100] },
    { count: 101, batches: [100, 1] },
  ])("splits $count cards at the server's bound", async ({ count, batches }) => {
    const app = renderApp(<>{cards(count)}</>, { routes: { [READ]: answered } });

    await screen.findByText(`${count}.gcode`, {}, { timeout: 4000 });

    expect(app.requests().map(({ url }) => requested(url).length)).toEqual(batches);
  });

  it("confirms a Model the server leaves out as having no revision", async () => {
    renderApp(<>{cards(2)}</>, {
      routes: { [READ]: json({ items: [aCardRevision({ model_id: 2 })] }) },
    });

    await screen.findByText("leg.gcode");
    expect(screen.getByLabelText("Card 1").textContent).toBe("None");
  });

  it("gives up a read once every card that asked is gone", async () => {
    let aborted: AbortSignal | null | undefined;
    const app = renderApp(<>{cards(2)}</>, {
      routes: {
        [READ]: (_url, init) => {
          aborted = init?.signal;
          return new Promise(() => {});
        },
      },
    });
    await waitFor(() => expect(app.requests()).toHaveLength(1));
    expect(aborted?.aborted).toBe(false);

    app.unmount();

    await waitFor(() => expect(aborted?.aborted).toBe(true));
  });

  it("keeps the read of the cards that remain when one leaves", async () => {
    const answer = Promise.withResolvers<Response>();
    function Shrinking() {
      const [all, setAll] = useState(true);
      return (
        <>
          <Card id={1} />
          {all && <Card id={2} />}
          <button onClick={() => setAll(false)}>Leave</button>
        </>
      );
    }
    const app = renderApp(<Shrinking />, { routes: { [READ]: () => answer.promise } });
    await waitFor(() => expect(app.requests()).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: "Leave" }));
    answer.resolve(json({ items: [aCardRevision()] }));

    expect(await screen.findByText("leg.gcode")).toBeTruthy();
    expect(app.requests()).toHaveLength(1);
  });

  it("reads nothing for cards that leave before the batch is sent", async () => {
    const app = renderApp(<>{cards(3)}</>, { routes: { [READ]: answered } });

    app.unmount();
    await settled();

    expect(app.requests()).toEqual([]);
  });

  it("retries once after a server failure", async () => {
    let attempts = 0;
    renderApp(<Card />, {
      routes: {
        [READ]: (url) => (attempts++ === 0 ? json({ detail: "unavailable" }, 503) : answered(url)),
      },
    });

    expect(await screen.findByText("1.gcode", {}, { timeout: 4000 })).toBeTruthy();
    expect(attempts).toBe(2);
  });

  it("does not repeat a refused read", async () => {
    const app = renderApp(<Card />, { routes: { [READ]: json({ detail: "forbidden" }, 403) } });
    await settled();
    await act(() => new Promise((resolve) => setTimeout(resolve, 1200)));

    expect(app.requests()).toHaveLength(1);
    expect(screen.getByLabelText("Card 1").textContent).toBe("Pending");
  });

  it("hides what a retired session read", async () => {
    renderApp(<Card />, { routes: { [READ]: answered } });
    await screen.findByText("1.gcode");

    act(() => retirePrivateSessionScope());

    await waitFor(() => expect(screen.queryByText("1.gcode")).toBeNull());
  });
});

describe("refreshCardRevisions", () => {
  it("reads every displayed card again in one request", async () => {
    const app = renderApp(<>{cards(3)}</>, { routes: { [READ]: answered } });
    await screen.findByText("3.gcode");
    app.route({
      [READ]: (url: string) =>
        json({
          items: requested(url).map((id) =>
            aCardRevision({ model_id: id, original_filename: `new-${id}.gcode` }),
          ),
        }),
    });

    await act(() => refreshCardRevisions(app.client));

    expect(await screen.findByText("new-3.gcode")).toBeTruthy();
    expect(app.requests().map(({ url }) => requested(url))).toEqual([
      [1, 2, 3],
      [1, 2, 3],
    ]);
  });
});
