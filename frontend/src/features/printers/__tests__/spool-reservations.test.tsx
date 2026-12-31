/** Forecasts belong to one draft and one verified administrator. */
import {
  focusManager,
  onlineManager,
  QueryClient,
  QueryClientProvider,
  QueryObserver,
  useQueryClient,
} from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  refreshReservations,
  reservationKeys,
  useReservationCommands,
  useReservationObservationExpiry,
  useReservationPreview,
  useReservationQueue,
} from "@/features/printers/spool-reservations";
import { storeLogin } from "@/lib/auth";
import { AuthContext, type AuthState } from "@/lib/auth-context";
import { getSessionVersion } from "@/lib/session-transport";
import type { ReservationPreviewInput } from "@/types/spool-reservations";

const user = { id: 21, username: "admin", email: null, is_superuser: true };
const auth: AuthState = {
  user,
  verified: true,
  loading: false,
  login: async () => {},
  establishVerifiedSession: () => {},
  logout: async () => {},
  refresh: async () => {},
};
const draft: ReservationPreviewInput = {
  mode: "queue",
  file_id: 17,
  plate_index: 2,
  strategy: "manual",
  printer_id: 4,
  spool_selection_target: "proof",
  spool_id: 6,
  quantity: 1,
};

function wrapper(session = auth) {
  if (session.user) storeLogin("", session.user);
  const client = new QueryClient();
  return function Harness({ children }: { children: ReactNode }) {
    return (
      <AuthContext.Provider value={session}>
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      </AuthContext.Provider>
    );
  };
}
function json<T>(body: T) {
  return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  focusManager.setFocused(undefined);
  onlineManager.setOnline(true);
});

describe("reservation observations", () => {
  it("expires on the deadline without a render or user gesture", () => {
    vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
    vi.setSystemTime(new Date("2026-01-01T10:00:00Z"));
    const { result } = renderHook(() =>
      useReservationObservationExpiry({
        state: "fresh",
        observed_at: "2026-01-01T10:00:00Z",
        fresh_until: "2026-01-01T10:01:00Z",
      }),
    );
    act(() => vi.advanceTimersByTime(59_999));
    expect(result.current).toBe(false);
    act(() => vi.advanceTimersByTime(1));
    expect(result.current).toBe(true);
  });
});

describe("reservation queries", () => {
  it.each([
    { session: { ...auth, user: { ...user, is_superuser: false } }, input: draft },
    { session: { ...auth, verified: false }, input: draft },
    { session: auth, input: { ...draft, spool_selection_target: undefined } },
  ])("calls the forecast only for a verified admin with a bound plan", ({ session, input }) => {
    const fetchBoundary = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchBoundary);
    const { result } = renderHook(() => useReservationPreview(input), {
      wrapper: wrapper(session),
    });
    expect(result.current.fetchStatus).toBe("idle");
    expect(fetchBoundary).not.toHaveBeenCalled();
  });

  it("discards a delayed forecast for the previous quantity", async () => {
    const first = Promise.withResolvers<Response>();
    const fetchBoundary = vi
      .fn<typeof fetch>()
      .mockImplementationOnce(() => first.promise)
      .mockImplementation(async () => json({ quantity: 2, state: "shortage" }));
    vi.stubGlobal("fetch", fetchBoundary);
    const { result, rerender } = renderHook(
      (quantity) => useReservationPreview({ ...draft, quantity }),
      { initialProps: 1, wrapper: wrapper() },
    );
    await waitFor(() => expect(fetchBoundary).toHaveBeenCalledOnce());
    const signal = fetchBoundary.mock.calls[0]?.[1]?.signal;
    rerender(2);
    await waitFor(() => expect(result.current.data?.quantity).toBe(2));

    await act(async () => first.resolve(json({ quantity: 1, state: "fits" })));

    expect(signal?.aborted).toBe(true);
    expect(result.current.data).toMatchObject({ quantity: 2, state: "shortage" });
  });

  it("does not fetch review until it is active", async () => {
    const fetchBoundary = vi.fn<typeof fetch>().mockImplementation(async () => json({ jobs: [] }));
    vi.stubGlobal("fetch", fetchBoundary);
    const { rerender } = renderHook((open) => useReservationQueue({ job_id: 9 }, open), {
      initialProps: false,
      wrapper: wrapper(),
    });
    expect(fetchBoundary).not.toHaveBeenCalled();
    rerender(true);
    await waitFor(() => expect(fetchBoundary).toHaveBeenCalledOnce());
    expect(fetchBoundary.mock.calls[0]?.[0]).toBe("/api/v1/spoolman/reservations/queue?job_id=9");
  });

  it("waits for explicit recheck after focus or connectivity returns", async () => {
    const fetchBoundary = vi.fn<typeof fetch>().mockImplementation(async () => json({ jobs: [] }));
    vi.stubGlobal("fetch", fetchBoundary);
    focusManager.setFocused(false);
    const { result } = renderHook(() => useReservationQueue({}), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    await act(async () => {
      focusManager.setFocused(true);
      onlineManager.setOnline(false);
      onlineManager.setOnline(true);
    });
    expect(fetchBoundary).toHaveBeenCalledOnce();

    await act(async () => result.current.refetch());
    expect(fetchBoundary).toHaveBeenCalledTimes(2);
  });

  it("refreshes scoped reads following a successful conditional edit", async () => {
    const fetchBoundary = vi.fn<typeof fetch>().mockImplementation(async (url, init) => {
      if (init?.method === "PUT") return json({ margin_g: "2.5", etag: '"fresh"' });
      if (String(url).endsWith("/preview")) return json({ state: "fits" });
      return json({ jobs: [] });
    });
    vi.stubGlobal("fetch", fetchBoundary);
    const { result } = renderHook(
      () => ({
        preview: useReservationPreview(draft),
        review: useReservationQueue({}),
        commands: useReservationCommands(),
      }),
      { wrapper: wrapper() },
    );
    await waitFor(() =>
      expect(result.current.preview.isSuccess && result.current.review.isSuccess).toBe(true),
    );

    await act(async () => {
      await result.current.commands.saveMargin("2.5", '"original"');
    });

    await waitFor(() => expect(fetchBoundary).toHaveBeenCalledTimes(5));
    const completedPaths = fetchBoundary.mock.calls.slice(3).map(([url]) => url);
    expect(completedPaths).toEqual(
      expect.arrayContaining([
        "/api/v1/spoolman/reservations/preview",
        "/api/v1/spoolman/reservations/queue",
      ]),
    );
  });
});

describe("reservation refresh after composer close", () => {
  it.each(["same preview", "different preview", "queue"] as const)(
    "refreshes an active %s reader",
    async (reader) => {
      const fetchBoundary = vi.fn<typeof fetch>().mockImplementation(async () => json({}));
      vi.stubGlobal("fetch", fetchBoundary);
      const { result } = renderHook(
        () => ({
          client: useQueryClient(),
          closing: useReservationPreview(draft),
          peer: useReservationPreview(
            reader === "same preview"
              ? draft
              : reader === "different preview"
                ? { ...draft, quantity: 2 }
                : null,
          ),
          review: useReservationQueue({}, reader === "queue"),
        }),
        { wrapper: wrapper() },
      );
      await waitFor(() => {
        expect(result.current.closing.isSuccess).toBe(true);
        expect((reader === "queue" ? result.current.review : result.current.peer).isSuccess).toBe(
          true,
        );
      });
      fetchBoundary.mockClear();

      await act(async () => {
        await refreshReservations(result.current.client, getSessionVersion(), {
          input: draft,
          refetch: result.current.closing.refetch,
        });
      });

      expect(fetchBoundary).toHaveBeenCalledOnce();
      const [url, init] = fetchBoundary.mock.calls[0] ?? [];
      const quantity = init?.body ? JSON.parse(String(init.body)).quantity : undefined;
      expect([url, quantity]).toEqual(
        reader === "queue"
          ? ["/api/v1/spoolman/reservations/queue", undefined]
          : ["/api/v1/spoolman/reservations/preview", reader === "same preview" ? 1 : 2],
      );
    },
  );

  it("retires the pending preview on close", async () => {
    const pending = Promise.withResolvers<Response>();
    const fetchBoundary = vi
      .fn<typeof fetch>()
      .mockImplementationOnce(() => pending.promise)
      .mockImplementation(async () => json({ state: "shortage" }));
    vi.stubGlobal("fetch", fetchBoundary);
    const { result, rerender } = renderHook(
      (open) => ({ client: useQueryClient(), preview: useReservationPreview(open ? draft : null) }),
      { initialProps: true, wrapper: wrapper() },
    );
    await waitFor(() => expect(fetchBoundary).toHaveBeenCalledOnce());
    const signal = fetchBoundary.mock.calls[0]?.[1]?.signal;
    await act(async () => {
      await refreshReservations(result.current.client, getSessionVersion(), {
        input: draft,
        refetch: result.current.preview.refetch,
      });
      pending.resolve(json({ state: "fits" }));
    });

    expect(signal?.aborted).toBe(true);
    expect(fetchBoundary).toHaveBeenCalledOnce();
    expect(result.current.preview.data).toBeUndefined();
    rerender(false);
    rerender(true);
    await waitFor(() => expect(result.current.preview.data?.state).toBe("shortage"));
    expect(fetchBoundary).toHaveBeenCalledTimes(2);
  });

  it("observes session retirement during cancellation", async () => {
    const client = new QueryClient();
    const session = getSessionVersion();
    const queryKey = reservationKeys.preview(session, draft);
    const pending = Promise.withResolvers<string>();
    const queryFn = vi.fn<() => Promise<string>>(() => pending.promise);
    const observer = new QueryObserver(client, { queryKey, queryFn });
    const unsubscribe = observer.subscribe(() => {});
    try {
      expect(queryFn).toHaveBeenCalledOnce();
      const refresh = refreshReservations(client, session);
      storeLogin("", user);
      await refresh;
      expect(queryFn).toHaveBeenCalledOnce();
    } finally {
      unsubscribe();
      client.clear();
    }
  });
});
