/**
 * A person at the machine acts on this screen with the part in hand and without an account.
 * It may offer the confirmation only for a bed that waits, and never claim one that did not
 * happen.
 */
import "@testing-library/jest-dom/vitest";
import { onlineManager } from "@tanstack/react-query";
import { Outlet, useLocation } from "@tanstack/react-router";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Bed, BedNextPrint, BedPrint } from "@/lib/api/bed-labels";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { BedScreen } from "../screen";

const BED = "GET /api/v1/bed-labels/k3y";
const CLEAR = "POST /api/v1/bed-labels/k3y/clear";
const CONFIRM = { name: "The bed is clear" };

const plate: BedPrint = {
  id: 5,
  name: "Bracket.gcode",
  ended: "completed",
  finished_at: null,
  has_image: false,
  has_finish_photo: false,
  can_judge: true,
};
const following: BedNextPrint = {
  id: 9,
  name: "Hinge.gcode",
  has_image: false,
  start_at: null,
  hold_reason: null,
  blocked_reason: null,
};

const aBed = (fields: Partial<Bed> = {}): Bed => ({
  printer_name: "Bench printer",
  status: "ready",
  waits_for_release: true,
  has_current_print: false,
  current_name: null,
  remaining_minutes: null,
  paused_queue: false,
  maintenance: false,
  prints: [],
  next_print: null,
  ...fields,
});

const reads = (fields: Partial<Bed>): RouteTable => ({ [BED]: json(aBed(fields)) });
const clears = (confirmed: boolean): RouteTable => ({ [CLEAR]: json({ confirmed }) });

const openScreen = (fields: Partial<Bed>, routes: RouteTable = {}) =>
  renderApp(<BedScreen token="k3y" />, { routes: { ...reads(fields), ...routes } });

const answer = (...prints: { id: number; verdict: "good" | "bad" | null }[]) => ({
  method: "POST",
  url: "/api/v1/bed-labels/k3y/clear",
  body: JSON.stringify({ prints }),
});

const finds = (...texts: (string | RegExp)[]) =>
  Promise.all(texts.map((text) => screen.findByText(text)));

describe("BedScreen", () => {
  afterEach(() => {
    onlineManager.setOnline(true);
    vi.unstubAllGlobals();
  });

  it("changes nothing by being opened", async () => {
    const { requests } = openScreen({ prints: [plate], next_print: following });
    await screen.findByRole("button", CONFIRM);

    expect(requests().every(({ method }) => method === "GET")).toBe(true);
  });

  it("asks only for the bed of its label", async () => {
    const { requests } = openScreen({ prints: [plate] });
    await screen.findByRole("button", CONFIRM);

    expect(new Set(requests().map(({ url }) => url))).toEqual(new Set(["/api/v1/bed-labels/k3y"]));
  });

  it("shows the print on the bed with the one that starts next", async () => {
    openScreen({ prints: [plate], next_print: following });

    for (const line of await finds(
      "Bench printer",
      "Bracket",
      "Finished",
      "Hinge",
      "Starts once the bed is confirmed.",
    ))
      expect(line).toBeVisible();
  });

  it("shows the saved finish photo of the waiting print", async () => {
    openScreen({ prints: [{ ...plate, has_finish_photo: true }], next_print: following });
    const photo = await screen.findByRole("img", { name: "Photo of Bracket when it ended" });
    expect(photo).toHaveAttribute("src", "/api/v1/bed-labels/k3y/prints/5/finish-photo");
  });

  it("shows the picture of each print that has one", async () => {
    const { container } = openScreen({
      prints: [{ ...plate, has_image: true }],
      next_print: following,
    });
    await finds("Bracket");

    expect(
      [...container.querySelectorAll("img")].map((image) => image.getAttribute("src")),
    ).toEqual(["/api/v1/bed-labels/k3y/prints/5/image"]);
  });

  it.each([
    { ended: "failed" as const, text: "Failed" },
    { ended: "cancelled" as const, text: "Cancelled" },
    { ended: "unknown" as const, text: "Ended, result unknown" },
  ])("says how a $ended print ended", async ({ ended, text }) => {
    openScreen({ prints: [{ ...plate, ended }] });

    for (const line of await finds(text)) expect(line).toBeVisible();
  });

  it("confirms the bed of the print it shows", async () => {
    const { requestsWithMethod, route } = openScreen({ prints: [plate], next_print: following });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ ...clears(true), ...reads({ next_print: following }) });

    await userEvent.click(confirm);

    expect(await screen.findByRole("heading", { name: "Bed confirmed" })).toBeVisible();
    for (const line of await finds("Hinge", "Starts as soon as the printer is ready."))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
    expect(requestsWithMethod("POST")).toEqual([answer({ id: 5, verdict: null })]);
  });

  it.each([
    { choice: "Well", verdict: "good" as const },
    { choice: "Badly", verdict: "bad" as const },
  ])("sends that the print came out $verdict", async ({ choice, verdict }) => {
    const { requestsWithMethod, route } = openScreen({ prints: [plate] });
    route({ ...clears(true) });

    await userEvent.click(await screen.findByRole("button", { name: choice }));
    expect(screen.getByRole("button", { name: choice })).toHaveAttribute("aria-pressed", "true");
    expect(requestsWithMethod("POST")).toEqual([]);
    await userEvent.click(screen.getByRole("button", CONFIRM));

    await waitFor(() => expect(requestsWithMethod("POST")).toEqual([answer({ id: 5, verdict })]));
  });

  it("takes an answer back when it is pressed again", async () => {
    const { requestsWithMethod, route } = openScreen({ prints: [plate] });
    route({ ...clears(true) });
    const bad = await screen.findByRole("button", { name: "Badly" });

    await userEvent.click(bad);
    await userEvent.click(bad);
    await userEvent.click(screen.getByRole("button", CONFIRM));

    await waitFor(() =>
      expect(requestsWithMethod("POST")).toEqual([answer({ id: 5, verdict: null })]),
    );
  });

  it("does not ask about a print that somebody already judged", async () => {
    openScreen({ prints: [{ ...plate, can_judge: false }] });

    expect(await screen.findByRole("button", CONFIRM)).toBeEnabled();
    expect(screen.queryByRole("group", { name: "How did it come out?" })).toBeNull();
  });

  it("confirms every print left on the bed with one press, each with its answer", async () => {
    const older = { ...plate, id: 4, name: "Clip.gcode" };
    const { requestsWithMethod, route } = openScreen({ prints: [plate, older] });
    const [first] = await screen.findAllByRole("group", { name: "How did it come out?" });
    await userEvent.click(within(first!).getByRole("button", { name: "Badly" }));
    route({ ...clears(true), ...reads({}) });

    await userEvent.click(screen.getByRole("button", CONFIRM));

    expect(await screen.findByRole("heading", { name: "Bed confirmed" })).toBeVisible();
    expect(requestsWithMethod("POST")).toEqual([
      answer({ id: 5, verdict: "bad" }, { id: 4, verdict: null }),
    ]);
  });

  it("follows the next print once it starts", async () => {
    const { route } = openScreen({ prints: [plate], next_print: following });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({
      ...clears(true),
      ...reads({ status: "printing", has_current_print: true, current_name: "Hinge.gcode" }),
    });

    await userEvent.click(confirm);

    for (const line of await finds("Bed confirmed", "Printing now", "Hinge"))
      expect(line).toBeVisible();
  });

  it("does not claim a bed that another phone confirmed first", async () => {
    const { route } = openScreen({ prints: [plate] });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ ...clears(false), ...reads({}) });

    await userEvent.click(confirm);

    for (const line of await finds("Someone already took care of this bed"))
      expect(line).toBeVisible();
    expect(screen.queryByText("Bed confirmed")).toBeNull();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("asks again when a newer print ended behind an old screen", async () => {
    const newer = { ...plate, id: 6, name: "Knob.gcode" };
    const { route } = openScreen({ prints: [plate] });
    const confirm = await screen.findByRole("button", CONFIRM);
    route({ ...clears(false), ...reads({ prints: [newer] }) });

    await userEvent.click(confirm);

    for (const line of await finds("Knob", /^Someone already took care of that print\./))
      expect(line).toBeVisible();
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
  });

  it("follows a bed that another phone confirms while it is open", async () => {
    const { route } = openScreen({ prints: [plate] });
    await screen.findByRole("button", CONFIRM);

    route(reads({}));
    act(() => onlineManager.setOnline(false));
    act(() => onlineManager.setOnline(true));

    expect(await screen.findByText("This printer is not waiting for anyone.")).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("keeps the button when PrintStash does not answer the confirmation", async () => {
    openScreen(
      { prints: [plate] },
      { [CLEAR]: () => Promise.reject(new TypeError("Failed to fetch")) },
    );

    await userEvent.click(await screen.findByRole("button", CONFIRM));

    expect(await screen.findByRole("alert")).toHaveTextContent("PrintStash did not answer.");
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
    expect(screen.queryByText("Bed confirmed")).toBeNull();
  });

  it.each([
    { status: "printing" as const, left: 80, texts: ["Printing now", /1h 20m/] },
    { status: "paused" as const, left: null, texts: ["Paused"] },
    { status: "offline" as const, left: null, texts: [/^The printer is not answering/] },
  ])("offers no confirmation while a print is $status", async ({ status, left, texts }) => {
    openScreen({
      prints: [plate],
      status,
      has_current_print: true,
      current_name: "Knob.gcode",
      remaining_minutes: left,
    });

    for (const line of await finds(
      "Knob",
      ...texts,
      "You can confirm the bed when this print ends.",
    ))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it.each([
    { asks: true, text: "Starts once the bed is confirmed." },
    { asks: false, text: "Starts as soon as the printer is ready." },
  ])("tells during a print what the next one waits for: $text", async ({ asks, text }) => {
    openScreen({
      waits_for_release: asks,
      status: "printing",
      has_current_print: true,
      current_name: "Knob.gcode",
      next_print: following,
    });

    for (const line of await finds("Knob", "Hinge", text)) expect(line).toBeVisible();
  });

  it("says that nothing waits", async () => {
    openScreen({});

    for (const line of await finds("Nothing to confirm", "This printer is not waiting for anyone."))
      expect(line).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("says that the printer does not ask", async () => {
    openScreen({ waits_for_release: false });

    for (const line of await finds("This printer starts the next print without asking."))
      expect(line).toBeVisible();
  });

  it.each([
    { bed: { paused_queue: true }, next: {}, text: "New prints are paused on this printer." },
    { bed: { maintenance: true }, next: {}, text: /^The printer is in maintenance/ },
    {
      bed: { status: "offline" as const },
      next: {},
      text: "Starts when the printer is back online.",
    },
    {
      bed: { status: "error" as const },
      next: {},
      text: /clears the error on the printer\.$/,
    },
    { bed: {}, next: { hold_reason: "feed_slot_empty" }, text: "An assigned feed is empty." },
    { bed: {}, next: { start_at: "2999-06-15T12:00:00Z" }, text: /^Starts Jun 15/ },
    { bed: {}, next: { blocked_reason: "kept_for_scheduled_print" }, text: /another print/i },
  ])("promises no start that something else holds back: $text", async ({ bed, next, text }) => {
    openScreen({ prints: [plate], next_print: { ...following, ...next }, ...bed });

    for (const line of await finds(text)) expect(line).toBeVisible();
    expect(screen.queryByText("Starts once the bed is confirmed.")).toBeNull();
    expect(screen.getByRole("button", CONFIRM)).toBeEnabled();
  });

  it("comes back to the label after the sign-in it asks for", async () => {
    function SignInPage() {
      return <p>Signing in for {useLocation().state.signInReturn}</p>;
    }
    renderApp(<Outlet />, {
      routes: { [BED]: json({ detail: "not_authenticated" }, 401) },
      routerRoutes: [
        { path: "/", element: <BedScreen token="k3y" /> },
        { path: "/login", element: <SignInPage /> },
      ],
    });
    expect(await screen.findByRole("heading", { name: "Sign in to use this label" })).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Signing in for /bed/k3y")).toBeVisible();
  });

  it("explains an account that may not confirm this bed", async () => {
    openScreen({}, { [BED]: json({ detail: "printer_permission_denied" }, 403) });

    expect(
      await screen.findByRole("heading", { name: "Your account cannot confirm this bed" }),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("explains a label that was replaced", async () => {
    openScreen({}, { [BED]: json({ detail: "not_found" }, 404) });

    expect(
      await screen.findByRole("heading", { name: "This label no longer works" }),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps the answer through a read that fails", async () => {
    const { requestsWithMethod, route } = openScreen({ prints: [plate] });
    await userEvent.click(await screen.findByRole("button", { name: "Badly" }));
    act(() => onlineManager.setOnline(false));
    act(() => onlineManager.setOnline(true));
    route({ ...clears(true) });

    expect(await screen.findByRole("button", { name: "Badly" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await userEvent.click(screen.getByRole("button", CONFIRM));

    await waitFor(() =>
      expect(requestsWithMethod("POST")).toEqual([answer({ id: 5, verdict: "bad" })]),
    );
  });

  it("says that it waits when there were too many requests", async () => {
    openScreen({}, { [BED]: json({ detail: "rate_limited" }, 429) });

    expect(await screen.findByRole("heading", { name: "Too many requests" })).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();
  });

  it("withdraws the button when a read fails", async () => {
    const { route } = openScreen({}, { [BED]: json({}, 503) });
    expect(
      await screen.findByRole("heading", { name: "No connection to PrintStash" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();

    route(reads({ prints: [plate] }));
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("button", CONFIRM)).toBeEnabled();
  });

  it("withdraws the button while the phone is offline", async () => {
    openScreen({ prints: [plate] });
    await screen.findByRole("button", CONFIRM);

    act(() => onlineManager.setOnline(false));
    expect(screen.getByRole("heading", { name: "No connection to PrintStash" })).toBeVisible();
    expect(screen.queryByRole("button", CONFIRM)).toBeNull();

    act(() => onlineManager.setOnline(true));
    await waitFor(() => expect(screen.getByRole("button", CONFIRM)).toBeEnabled());
  });
});
