/** Home's arrangement edits: what each gesture does to the draft, and what reaches the account. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HomeLayout, Placement } from "@/lib/api/home";
import {
  adminSession,
  json,
  renderApp,
  type RenderAppOptions,
  type RouteTable,
} from "@/test-support/render";
import { HomeDashboard, HomeEditActions } from "../home-dashboard";
import { useHomeEditor } from "../use-home-editor";

const CLOCK: Placement = { widget: "clock", x: 0, y: 0, w: 3, h: 2 };
const ATTENTION: Placement = { widget: "attention", x: 3, y: 0, w: 3, h: 2 };
const GRID_WIDTH = 1424;
const COLUMN = 120;
const ROW = 88;

function arrangement(widgets: Placement[], customized = true): HomeLayout {
  return { widgets, customized };
}

function Home() {
  const editor = useHomeEditor();
  return (
    <>
      <HomeEditActions editor={editor} />
      <HomeDashboard editor={editor} />
    </>
  );
}

async function openHome(
  widgets: Placement[] = [CLOCK, ATTENTION],
  { routes, ...options }: Omit<RenderAppOptions, "auth" | "at"> = {},
) {
  const table: RouteTable = {
    "GET /api/v1/home/layout": json(arrangement(widgets)),
    "GET /api/v1/fleet/overview": json({ has_printers: false, attention: [], running: [] }),
    "GET /api/v1/inbox/attention": json([]),
    "GET /api/v1/storage/write-state": json({ state: "ready" }),
    ...routes,
  };
  const app = renderApp(<Home />, {
    at: "/home",
    auth: adminSession({ verified: true }),
    routes: table,
    ...options,
  });
  await waitFor(() =>
    expect(app.requests().some(({ url }) => url === "/api/v1/home/layout")).toBe(true),
  );
  return {
    ...app,
    saved: (): Placement[][] =>
      app.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body).widgets),
  };
}

const customize = async () =>
  userEvent.click(await screen.findByRole("button", { name: "Customize" }));
const done = () => userEvent.click(screen.getByRole("button", { name: "Done" }));
const grip = (name: string) => screen.getByRole("button", { name: `Move ${name}` });
const card = (name: string) => grip(name).parentElement!;

function drag(handle: Element, columns: number, rows: number) {
  fireEvent.pointerDown(handle, { button: 0, pointerId: 1, clientX: 500, clientY: 500 });
  fireEvent.pointerMove(handle, {
    pointerId: 1,
    clientX: 500 + columns * COLUMN,
    clientY: 500 + rows * ROW,
  });
}
const release = (handle: Element) => fireEvent.pointerUp(handle, { pointerId: 1 });

class TranslationMatrix {
  readonly e: number;
  readonly f: number;
  constructor(transform = "") {
    const [x = 0, y = 0] = (transform.match(/-?\d+(?:\.\d+)?(?=px)/g) ?? []).map(Number);
    this.e = x;
    this.f = y;
  }
}

describe("HomeDashboard", () => {
  let gridWidth = GRID_WIDTH;

  beforeEach(() => {
    gridWidth = GRID_WIDTH;
    vi.stubGlobal("DOMMatrixReadOnly", TranslationMatrix);
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => gridWidth);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
      () => new DOMRect(0, 0, gridWidth, 0),
    );
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each([
    { key: "{ArrowRight}", says: "Clock moved to column 2, row 1.", cell: { x: 1 } },
    {
      key: "{Shift>}{ArrowDown}{/Shift}",
      says: "Clock is now 3 columns by 3 rows.",
      cell: { h: 3 },
    },
  ])("arranges a widget from its grip with $key", async ({ key, says, cell }) => {
    const { saved } = await openHome([CLOCK]);
    await customize();

    grip("Clock").focus();
    await userEvent.keyboard(key);
    expect(screen.getByText(says)).toBeInTheDocument();
    await done();

    await waitFor(() => expect(saved()).toEqual([[{ ...CLOCK, ...cell }]]));
  });

  it("leaves other keys on the grip to the page", async () => {
    const { requestsWithMethod } = await openHome([CLOCK]);
    await customize();

    grip("Clock").focus();
    await userEvent.keyboard("{Home}");
    await done();

    expect(await screen.findByRole("button", { name: "Customize" })).toBeVisible();
    expect(requestsWithMethod("PUT")).toEqual([]);
  });

  it("resizes a widget from its corner with the arrow keys", async () => {
    const { saved } = await openHome([CLOCK]);
    await customize();

    screen.getByRole("button", { name: "Resize Clock" }).focus();
    await userEvent.keyboard("{ArrowRight}");
    await done();

    await waitFor(() => expect(saved()).toEqual([[{ ...CLOCK, w: 4 }]]));
  });

  it("trades places with the widget it is dragged onto", async () => {
    const { saved } = await openHome();
    await customize();

    drag(card("Clock"), 3, 0);
    release(card("Clock"));
    expect(screen.getByText("Clock moved to column 4, row 1.")).toBeInTheDocument();
    await done();

    await waitFor(() => expect(saved()).toHaveLength(1));
    expect(saved()[0]).toEqual(
      expect.arrayContaining([
        { ...CLOCK, x: 3 },
        { ...ATTENTION, x: 0 },
      ]),
    );
  });

  it("keeps a dragged card under the pointer until it is dropped", async () => {
    await openHome();
    await customize();
    const held = card("Clock").parentElement!;

    drag(card("Clock"), 3, 0);
    expect(held).toHaveStyle({ transform: "translate(360px, 0px)", gridColumn: "1 / span 3" });

    release(card("Clock"));
    expect(held).toHaveStyle({ gridColumn: "4 / span 3" });
  });

  it.each([
    { edge: "right edge", handle: ".cursor-ew-resize", size: { w: 5, h: 2 } },
    { edge: "bottom edge", handle: ".cursor-ns-resize", size: { w: 3, h: 4 } },
    { edge: "corner", handle: ".cursor-nwse-resize", size: { w: 5, h: 4 } },
  ])("resizes from the $edge along the axes it controls", async ({ handle, size }) => {
    const { saved } = await openHome([CLOCK]);
    await customize();
    const edge = card("Clock").querySelector(handle)!;

    drag(edge, 2, 2);
    release(edge);
    expect(
      screen.getByText(`Clock is now ${size.w} columns by ${size.h} rows.`),
    ).toBeInTheDocument();
    await done();

    await waitFor(() => expect(saved()).toEqual([[{ ...CLOCK, ...size }]]));
  });

  it.each([
    { press: "that barely travels", button: 0, travel: 2 },
    { press: "of the secondary button", button: 2, travel: 400 },
  ])("ignores a press $press", async ({ button, travel }) => {
    const { requestsWithMethod } = await openHome([CLOCK]);
    await customize();
    const handle = card("Clock");

    fireEvent.pointerDown(handle, { button, pointerId: 1, clientX: 500, clientY: 500 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 500 + travel, clientY: 500 });
    release(handle);
    await done();

    expect(await screen.findByRole("button", { name: "Customize" })).toBeVisible();
    expect(requestsWithMethod("PUT")).toEqual([]);
  });

  it("stops following the pointer when the system cancels the drag", async () => {
    await openHome([CLOCK]);
    await customize();
    const handle = card("Clock");

    drag(handle, 1, 0);
    fireEvent.pointerCancel(handle, { pointerId: 1 });
    fireEvent.pointerMove(handle, { pointerId: 1, clientX: 1400, clientY: 500 });

    expect(handle.parentElement).toHaveStyle({ gridColumn: "2 / span 3" });
  });

  it("slides a pushed widget from the cell it was drawn in", async () => {
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(
      function (this: HTMLElement) {
        return (Number.parseInt(this.style.gridRow, 10) - 1) * ROW || 0;
      },
    );
    vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(
      function (this: HTMLElement) {
        return (Number.parseInt(this.style.gridColumn, 10) - 1) * COLUMN || 0;
      },
    );
    const starts: string[] = [];
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
      function (this: HTMLElement) {
        if (this.dataset.widget) starts.push(`${this.dataset.widget} ${this.style.transform}`);
        return 0;
      },
    );
    await openHome([CLOCK, ATTENTION], { matchesMedia: (query) => query.includes("min-width") });
    await customize();

    grip("Clock").focus();
    await userEvent.keyboard("{ArrowRight}");

    expect(starts).toEqual(["clock translate(-120px, 0px)", "attention translate(0px, -176px)"]);
    expect(card("Clock").parentElement!.style.transform).toBe("");
  });

  it("returns to the stored arrangement when the edit is cancelled", async () => {
    const { requestsWithMethod } = await openHome();
    await customize();

    await userEvent.click(screen.getByRole("button", { name: "Remove Clock" }));
    expect(screen.getByText("Clock removed.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Move Clock" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await customize();

    expect(grip("Clock")).toBeVisible();
    expect(requestsWithMethod("PUT")).toEqual([]);
  });

  it("adds a chosen widget to the first free cell", async () => {
    const { saved } = await openHome([ATTENTION]);
    await customize();

    await userEvent.click(screen.getByRole("button", { name: "Add widget" }));
    const dialog = screen.getByRole("dialog", { name: "Add widgets" });
    await userEvent.type(within(dialog).getByRole("searchbox"), "clock");
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Clock" }));
    await userEvent.click(within(dialog).getByRole("button", { name: /^Add 1/ }));
    expect(screen.getByText("Clock added.")).toBeInTheDocument();
    await done();

    await waitFor(() => expect(saved()).toEqual([[ATTENTION, CLOCK]]));
  });

  it("keeps the draft on screen when saving it fails", async () => {
    await openHome([CLOCK], {
      routes: { "PUT /api/v1/home/layout": json({ detail: "unavailable" }, 503) },
    });
    await customize();
    grip("Clock").focus();
    await userEvent.keyboard("{ArrowRight}");
    await done();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The layout could not be saved. Try again.",
    );
    expect(card("Clock").parentElement).toHaveStyle({ gridColumn: "2 / span 3" });
  });

  it("restores the default arrangement after confirmation", async () => {
    const { requestsWithMethod } = await openHome([CLOCK], {
      routes: { "DELETE /api/v1/home/layout": json(arrangement([ATTENTION], false)) },
    });
    await customize();

    await userEvent.click(screen.getByRole("button", { name: "Restore default layout" }));
    const dialog = screen.getByRole("dialog", { name: "Restore the default Home?" });
    expect(requestsWithMethod("DELETE")).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Restore default layout" }));

    await customize();
    expect(grip("Requires attention")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Move Clock" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Restore default layout" })).toBeNull();
  });

  it("stacks the widgets in reading order when a pane narrows the page", async () => {
    gridWidth = 900;
    await openHome([
      { ...CLOCK, widget: "inbox", y: 4 },
      { ...CLOCK, widget: "library_figures", y: 2 },
      { ...ATTENTION, widget: "print_month", w: 6 },
      { ...ATTENTION, widget: "utilization", y: 6, w: 6 },
    ]);

    await screen.findByRole("region", { name: "Last 30 days" });
    const widgets = ["Last 30 days", "Library", "Inbox", "Printer utilization"];
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent),
    ).toEqual(widgets);
  });

  it.each([
    { screenSize: "wide", wide: true, says: "Home has no widgets. Customize it to add some." },
    {
      screenSize: "narrow",
      wide: false,
      says: "Home has no widgets. Customize it on a wider screen.",
    },
  ])("says how to fill an empty Home on a $screenSize screen", async ({ wide, says }) => {
    await openHome([], { matchesMedia: () => wide });

    expect(await screen.findByText(says)).toBeVisible();
    expect(screen.queryAllByRole("button", { name: "Customize" })).toHaveLength(wide ? 1 : 0);
  });

  it("reads the arrangement again after it could not be loaded", async () => {
    const { route } = await openHome([CLOCK], {
      routes: { "GET /api/v1/home/layout": json({ detail: "unavailable" }, 503) },
    });
    expect(await screen.findByText("Home could not be loaded.")).toBeVisible();

    route({ "GET /api/v1/home/layout": json(arrangement([CLOCK])) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", { name: "Customize" })).toBeVisible();
  });
});

describe("blocked uploads", () => {
  const routes: RouteTable = {
    "GET /api/v1/storage/write-state": json({ state: "roots_unconfirmed" }),
  };

  it("are announced above a Home arranged without the attention list", async () => {
    await openHome([CLOCK], { routes });

    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("New uploads are blocked");
    expect(within(notice).getByRole("link", { name: "Open Storage" })).toHaveAttribute(
      "href",
      "/settings?section=storage",
    );
  });

  it("leave an error with a retry when the state cannot be read any more", async () => {
    const app = await openHome([CLOCK], {
      routes: { "GET /api/v1/storage/write-state": json({ state: "restart_pending" }) },
    });
    await screen.findByText("Restart PrintStash to allow uploads");

    app.route({ "GET /api/v1/storage/write-state": json({ detail: "unavailable" }, 500) });
    await act(() => app.client.refetchQueries({ queryKey: ["storage", "write-state"] }));
    expect(await screen.findByText("Upload status is unavailable.")).toBeVisible();

    app.route({ "GET /api/v1/storage/write-state": json({ state: "ready" }) });
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByText("Upload status is unavailable.")).toBeNull());
  });

  it("are announced once when the attention list is on Home", async () => {
    await openHome([CLOCK, ATTENTION], { routes });

    expect(await screen.findAllByText("New uploads are blocked")).toHaveLength(1);
    expect(screen.queryByRole("link", { name: "Open Storage" })).toBeNull();
  });
});
