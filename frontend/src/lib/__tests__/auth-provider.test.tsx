/*
 * The session, as the rest of the app sees it.
 *
 * A stored token is a claim, not a fact — it can be revoked, expired, or
 * belong to a user who has since been disabled. So the provider confirms it
 * with the server on mount and clears the login when the server disagrees.
 * Trusting local storage instead leaves the app rendering an admin's UI for
 * somebody whose account was turned off, until the first write 403s.
 *
 * A check lost with the connection says nothing about the session, so it is
 * asked again when the server returns, a bounded number of times.
 *
 * `loading` is what the shell waits on, and it must be false immediately when
 * there is nothing to confirm: a visitor with no session would otherwise sit
 * behind a spinner waiting for a request that is never made.
 *
 * Signing in is two calls, and the second decides who the user *is* — the token
 * response carries no id or admin flag. If that call fails the login is thrown
 * away rather than left half-applied, because a session that believes it is a
 * non-admin with id 0 is worse than no session at all.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useState } from "react";

import { ApiError } from "@/lib/errors";
import { AuthProvider } from "@/lib/auth-provider";
import { useAuth, type AuthApi } from "@/lib/auth-context";
import { clearLogin, getUser, storeLogin } from "@/lib/auth-store";
import { setEventSocketFactory, type EventSocket } from "@/lib/events";
import { RECOVERY_LIMIT } from "@/lib/read-recovery";
import type { UserRead } from "@/types";

function aUser(over: Partial<UserRead> = {}): UserRead {
  return {
    id: 7,
    username: "maker",
    email: null,
    is_superuser: false,
    is_active: true,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...over,
  };
}

function stubApi(over: Partial<AuthApi> = {}): AuthApi {
  return {
    login: vi.fn<AuthApi["login"]>().mockResolvedValue({
      access_token: "not-a-real-token",
      token_type: "bearer",
    }),
    logout: vi.fn<AuthApi["logout"]>().mockResolvedValue(undefined),
    getMe: vi.fn<AuthApi["getMe"]>().mockResolvedValue(aUser()),
    ...over,
  };
}

/** Renders the session state as text, plus buttons for each transition. */
function Probe() {
  const { user, loading, verified, login, logout, refresh, externalSessionCheck } = useAuth();
  return (
    <div>
      <p>{loading ? "loading" : user ? `signed in as ${user.username}` : "signed out"}</p>
      <span>{verified ? "verified session" : "unverified session"}</span>
      <span>{user?.is_superuser ? "administrator" : "member"}</span>
      {externalSessionCheck?.phase === "unavailable" && (
        <button type="button" onClick={externalSessionCheck.retry}>
          retry external session
        </button>
      )}
      <button type="button" onClick={() => void login("maker", "hunter2").catch(() => {})}>
        sign in
      </button>
      <button type="button" onClick={() => void logout().catch(() => {})}>
        sign out
      </button>
      <button type="button" onClick={() => void refresh().catch(() => {})}>
        refresh
      </button>
    </div>
  );
}

function renderProvider(over: Partial<AuthApi> = {}) {
  const api = stubApi(over);
  const result = render(
    <AuthProvider api={api}>
      <Probe />
    </AuthProvider>,
  );
  return { ...result, api };
}

/** A session already in browser storage, as a returning visit would have. */
function withStoredSession() {
  storeLogin("not-a-real-token", {
    id: 7,
    username: "maker",
    email: null,
    is_superuser: false,
  });
}

beforeEach(() => {
  window.localStorage.clear();
  clearLogin();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("AuthProvider", () => {
  it("discards private component state on a new session", async () => {
    function PrivateDraft() {
      const [draft, setDraft] = useState("");
      return (
        <input
          aria-label="Private draft"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
      );
    }
    withStoredSession();
    render(
      <AuthProvider api={stubApi()}>
        <Probe />
        <PrivateDraft />
      </AuthProvider>,
    );
    await screen.findByText("signed in as maker");
    fireEvent.change(screen.getByRole("textbox", { name: "Private draft" }), {
      target: { value: "Previous scope draft" },
    });

    await act(async () => withStoredSession());

    expect(screen.getByRole("textbox", { name: "Private draft" })).toHaveValue("");
  });

  describe("a visitor with no stored session", () => {
    it("is ready at once", () => {
      // There is nothing to confirm, so waiting would put a spinner in front of
      // a request that is never made.
      renderProvider();

      expect(screen.getByText("signed out")).toBeInTheDocument();
    });

    it("asks the server nothing", () => {
      const { api } = renderProvider();

      expect(api.getMe).not.toHaveBeenCalled();
    });
  });

  describe("a returning visit", () => {
    it("waits before claiming who the user is", () => {
      // A stored token is a claim, not a fact.
      withStoredSession();
      renderProvider({
        getMe: vi.fn<AuthApi["getMe"]>().mockReturnValue(new Promise(() => {})),
      });

      expect(screen.getByText("loading")).toBeInTheDocument();
    });

    it("confirms the stored session with the server", async () => {
      withStoredSession();
      const { api } = renderProvider();

      await waitFor(() => expect(api.getMe).toHaveBeenCalled());
    });

    it("adopts the identity the server reported", async () => {
      // The server is the authority on the admin flag; local storage is not.
      withStoredSession();
      renderProvider({
        getMe: vi.fn<AuthApi["getMe"]>().mockResolvedValue(aUser({ username: "admin" })),
      });

      expect(await screen.findByText("signed in as admin")).toBeInTheDocument();
    });

    it("clears a session the server no longer honours", async () => {
      // Otherwise the app renders for an account that was disabled, until the
      // first write 403s.
      withStoredSession();
      renderProvider({
        getMe: vi.fn<AuthApi["getMe"]>().mockRejectedValue(new Error("HTTP 401")),
      });

      expect(await screen.findByText("signed out")).toBeInTheDocument();
    });

    it("stops waiting even when the check fails", async () => {
      withStoredSession();
      renderProvider({
        getMe: vi.fn<AuthApi["getMe"]>().mockRejectedValue(new Error("HTTP 500")),
      });

      await waitFor(() => expect(screen.queryByText("loading")).toBeNull());
    });
  });

  it("keeps session validation pending through unrelated storage events", async () => {
    withStoredSession();
    let deliver: (user: UserRead) => void = () => {};
    renderProvider({
      getMe: () =>
        new Promise<UserRead>((resolve) => {
          deliver = resolve;
        }),
    });
    act(() =>
      window.dispatchEvent(
        new StorageEvent("storage", { key: "printstash.locale", newValue: "es" }),
      ),
    );
    expect(screen.getByText("loading")).toBeVisible();
    await act(async () => deliver(aUser()));
    expect(screen.getByText("signed in as maker")).toBeVisible();
  });

  it("verifies the server identity after another tab signs in", async () => {
    const current = aUser({ id: 9, username: "current" });
    const getMe = vi.fn<AuthApi["getMe"]>().mockResolvedValue(current);
    renderProvider({ getMe });
    act(() => {
      localStorage.setItem(
        "printstash.user",
        JSON.stringify({ ...current, username: "storage hint" }),
      );
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });
    expect(await screen.findByText("verified session")).toBeVisible();
    expect(screen.getByText("signed in as current")).toBeVisible();
    expect(screen.queryByText("signed in as storage hint")).toBeNull();
  });

  it("does not publish the prior tab session after external sign-out", async () => {
    const reply = Promise.withResolvers<UserRead>();
    const getMe = vi.fn<AuthApi["getMe"]>(() => reply.promise);
    renderProvider({ getMe });
    act(() => {
      localStorage.setItem("printstash.user", JSON.stringify(aUser()));
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });
    await waitFor(() => expect(getMe).toHaveBeenCalledOnce());
    act(() => {
      localStorage.removeItem("printstash.user");
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });
    await act(async () => reply.resolve(aUser()));
    expect(getMe.mock.calls[0]?.[0]?.signal?.aborted).toBe(true);
    expect(screen.getByText("signed out")).toBeVisible();
    expect(screen.getByText("unverified session")).toBeVisible();
  });

  it("recovers an external verification failure without publishing local hints", async () => {
    const current = aUser({ id: 8, username: "current" });
    const getMe = vi
      .fn<AuthApi["getMe"]>()
      .mockResolvedValueOnce(aUser())
      .mockRejectedValueOnce(new ApiError(503, "unavailable", "unavailable"))
      .mockResolvedValueOnce(current);
    withStoredSession();
    renderProvider({ getMe });
    expect(await screen.findByText("signed in as maker")).toBeVisible();
    act(() => {
      localStorage.setItem(
        "printstash.user",
        JSON.stringify({ ...current, username: "storage hint" }),
      );
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });

    const retry = await screen.findByRole("button", { name: "retry external session" });
    expect(screen.queryByText("signed in as maker")).toBeNull();
    expect(screen.queryByText("signed in as storage hint")).toBeNull();
    expect(getUser()?.id).toBe(8);
    await act(async () => retry.click());
    expect(await screen.findByText("signed in as current")).toBeVisible();
    expect(screen.getByText("verified session")).toBeVisible();
  });

  it("discards an external verification retry after sign-out", async () => {
    const reply = Promise.withResolvers<UserRead>();
    const getMe = vi
      .fn<AuthApi["getMe"]>()
      .mockRejectedValueOnce(new ApiError(503, "unavailable", "unavailable"))
      .mockImplementationOnce(() => reply.promise);
    renderProvider({ getMe });
    act(() => {
      localStorage.setItem("printstash.user", JSON.stringify(aUser()));
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });
    const retry = await screen.findByRole("button", { name: "retry external session" });
    act(() => retry.click());
    await waitFor(() => expect(getMe).toHaveBeenCalledTimes(2));
    act(() => {
      localStorage.removeItem("printstash.user");
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    });
    await act(async () => reply.resolve(aUser()));
    expect(getMe.mock.calls[1]?.[0]?.signal?.aborted).toBe(true);
    expect(screen.getByText("signed out")).toBeVisible();
    expect(screen.getByText("unverified session")).toBeVisible();
    expect(screen.queryByRole("button", { name: "retry external session" })).toBeNull();
  });

  it("accepts same-user auth changes after session validation", async () => {
    withStoredSession();
    renderProvider();
    expect(await screen.findByText("signed in as maker")).toBeVisible();
    act(() => storeLogin("", { id: 7, username: "maker", email: null, is_superuser: true }));
    expect(screen.getByText("administrator")).toBeVisible();
    act(() => clearLogin());
    expect(screen.getByText("signed out")).toBeVisible();
  });

  it("ignores bootstrap identity from a previous session", async () => {
    withStoredSession();
    let deliver: (user: UserRead) => void = () => {};
    renderProvider({
      getMe: () =>
        new Promise<UserRead>((resolve) => {
          deliver = resolve;
        }),
    });
    act(() => clearLogin());
    expect(screen.getByText("signed out")).toBeVisible();
    act(() => storeLogin("", { id: 9, username: "new-owner", email: null, is_superuser: false }));
    await act(async () => deliver(aUser()));
    expect(screen.getByText("signed in as new-owner")).toBeVisible();
    expect(screen.queryByText("signed in as maker")).toBeNull();
  });

  describe("signing in", () => {
    it("exchanges the credentials for a token", async () => {
      const { api } = renderProvider();

      screen.getByRole("button", { name: "sign in" }).click();

      await waitFor(() =>
        expect(api.login).toHaveBeenCalledWith(
          {
            username: "maker",
            password: "hunter2",
            remember_me: false,
          },
          expect.objectContaining({ signal: expect.any(AbortSignal) }),
        ),
      );
    });

    it("asks who the token belongs to", async () => {
      // The token response carries no id and no admin flag, so the second call
      // is what decides what the user may do.
      const { api } = renderProvider();

      screen.getByRole("button", { name: "sign in" }).click();

      await waitFor(() => expect(api.getMe).toHaveBeenCalled());
    });

    it("signs the user in under the identity the server gave", async () => {
      renderProvider();

      screen.getByRole("button", { name: "sign in" }).click();

      expect(await screen.findByText("signed in as maker")).toBeInTheDocument();
    });

    it("throws the login away when the identity call fails", async () => {
      // A session that believes it is a non-admin with id 0 is worse than no
      // session at all.
      renderProvider({
        getMe: vi.fn<AuthApi["getMe"]>().mockRejectedValue(new Error("HTTP 500")),
      });

      screen.getByRole("button", { name: "sign in" }).click();

      await waitFor(() => expect(screen.getByText("signed out")).toBeInTheDocument());
    });
  });

  describe("signing out", () => {
    it("tells the server", async () => {
      const { api } = renderProvider();

      screen.getByRole("button", { name: "sign out" }).click();

      await waitFor(() => expect(api.logout).toHaveBeenCalled());
    });

    it("ends the local session even when the server call fails", async () => {
      // The user asked to be signed out; leaving them signed in because a
      // network call failed is the opposite of what they asked for.
      withStoredSession();
      renderProvider({
        logout: vi.fn<AuthApi["logout"]>().mockRejectedValue(new Error("offline")),
      });
      await screen.findByText("signed in as maker");

      screen.getByRole("button", { name: "sign out" }).click();

      await waitFor(() => expect(screen.getByText("signed out")).toBeInTheDocument());
    });
  });

  describe("refreshing", () => {
    it("re-reads the identity from the server", async () => {
      // This is how an OIDC round trip lands: the cookie is already set, and
      // the app has to find out who it now belongs to.
      const { api } = renderProvider();

      screen.getByRole("button", { name: "refresh" }).click();

      await waitFor(() => expect(api.getMe).toHaveBeenCalled());
    });

    it("signs the user in from the refreshed identity", async () => {
      renderProvider();

      screen.getByRole("button", { name: "refresh" }).click();

      expect(await screen.findByText("signed in as maker")).toBeInTheDocument();
    });

    it("clears the session when the refresh is refused", async () => {
      withStoredSession();
      renderProvider({
        getMe: vi
          .fn<AuthApi["getMe"]>()
          .mockResolvedValueOnce(aUser())
          .mockRejectedValue(new Error("HTTP 401")),
      });
      await screen.findByText("signed in as maker");

      screen.getByRole("button", { name: "refresh" }).click();

      await waitFor(() => expect(screen.getByText("signed out")).toBeInTheDocument());
    });

    it("keeps the stored user when the first check meets a server error", async () => {
      withStoredSession();
      renderProvider({
        getMe: vi
          .fn<AuthApi["getMe"]>()
          .mockRejectedValue(new ApiError(503, "unavailable", "unavailable")),
      });

      expect(await screen.findByText("signed in as maker")).toBeInTheDocument();
    });

    it("keeps the user signed in when the server errors during a refresh", async () => {
      withStoredSession();
      renderProvider({
        getMe: vi
          .fn<AuthApi["getMe"]>()
          .mockResolvedValueOnce(aUser())
          .mockRejectedValue(new ApiError(503, "unavailable", "unavailable")),
      });
      await screen.findByText("signed in as maker");

      screen.getByRole("button", { name: "refresh" }).click();

      await act(async () => {});
      expect(screen.getByText("signed in as maker")).toBeInTheDocument();
    });

    it("keeps the user signed in when the connection drops during a refresh", async () => {
      withStoredSession();
      renderProvider({
        getMe: vi
          .fn<AuthApi["getMe"]>()
          .mockResolvedValueOnce(aUser())
          .mockRejectedValue(new TypeError("Failed to fetch")),
      });
      await screen.findByText("signed in as maker");

      screen.getByRole("button", { name: "refresh" }).click();

      await act(async () => {});
      expect(screen.getByText("signed in as maker")).toBeInTheDocument();
    });
  });
});

/** A late lifecycle operation must not replace or clear a newer verified session. */
describe("a session check lost with the connection", () => {
  const getMe = vi.fn<AuthApi["getMe"]>();
  let sockets: EventSocket[];

  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0);
    sockets = [];
    setEventSocketFactory(async () => {
      const socket: EventSocket = {
        onopen: null,
        onclose: null,
        onmessage: null,
        send: () => {},
        close: () => {},
      };
      sockets.push(socket);
      return socket;
    });
    getMe.mockReset();
    getMe.mockRejectedValue(new TypeError("Failed to fetch"));
    withStoredSession();
  });

  afterEach(() => {
    clearLogin();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  async function start() {
    const view = renderProvider({ getMe });
    await act(async () => vi.advanceTimersByTimeAsync(0));
    return view;
  }

  async function serverReturns() {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
      const socket = sockets.at(-1);
      socket?.onopen?.();
      socket?.onmessage?.({ data: JSON.stringify({ type: "resync" }) });
      await vi.advanceTimersByTimeAsync(0);
    });
  }

  it("verifies the session by itself once the server returns", async () => {
    await start();
    expect(screen.getByText("unverified session")).toBeVisible();
    getMe.mockResolvedValue(aUser());

    await serverReturns();

    expect(screen.getByText("verified session")).toBeVisible();
    expect(getMe).toHaveBeenCalledTimes(2);
  });

  it("never repeats a check the server failed", async () => {
    getMe.mockRejectedValue(new ApiError(500, "internal", "Failed"));
    await start();

    await serverReturns();

    expect(getMe).toHaveBeenCalledOnce();
    expect(sockets).toHaveLength(0);
  });

  it("stops after a bounded number of repeats", async () => {
    await start();

    for (let returns = 0; returns < RECOVERY_LIMIT + 3; returns += 1) await serverReturns();

    expect(getMe).toHaveBeenCalledTimes(1 + RECOVERY_LIMIT);
  });

  it("forgets the check after sign-out", async () => {
    await start();

    act(() => clearLogin());
    await serverReturns();

    expect(getMe).toHaveBeenCalledOnce();
  });

  it("forgets the check when the reader verifies the session first", async () => {
    await start();
    getMe.mockResolvedValue(aUser());
    fireEvent.click(screen.getByRole("button", { name: "refresh" }));
    await act(async () => vi.advanceTimersByTimeAsync(0));

    await serverReturns();

    expect(screen.getByText("verified session")).toBeVisible();
    expect(getMe).toHaveBeenCalledTimes(2);
  });

  it("forgets the check when the provider leaves", async () => {
    const { unmount } = await start();

    unmount();
    await serverReturns();

    expect(getMe).toHaveBeenCalledOnce();
  });
});

describe("session transition races", () => {
  it("retains verified identity after stale refresh", async () => {
    withStoredSession();
    const refresh = Promise.withResolvers<UserRead>();
    const getMe = vi
      .fn<AuthApi["getMe"]>()
      .mockResolvedValueOnce(aUser())
      .mockReturnValueOnce(refresh.promise);
    renderProvider({ getMe });
    expect(await screen.findByText("signed in as maker")).toBeVisible();
    screen.getByRole("button", { name: "refresh" }).click();
    await waitFor(() => expect(getMe).toHaveBeenCalledTimes(2));
    act(() => storeLogin("", { id: 9, username: "new-owner", email: null, is_superuser: false }));
    await act(async () => refresh.resolve(aUser()));
    expect(screen.getByText("signed in as new-owner")).toBeVisible();
  });

  it("retains verified identity after stale logout", async () => {
    withStoredSession();
    const logout = Promise.withResolvers<void>();
    renderProvider({ logout: () => logout.promise });
    expect(await screen.findByText("signed in as maker")).toBeVisible();
    screen.getByRole("button", { name: "sign out" }).click();
    act(() => storeLogin("", { id: 9, username: "new-owner", email: null, is_superuser: false }));
    await act(async () => logout.resolve());
    expect(screen.getByText("signed in as new-owner")).toBeVisible();
  });

  it("rejects stale login identity publication", async () => {
    const me = Promise.withResolvers<UserRead>();
    const getMe = vi.fn<AuthApi["getMe"]>().mockReturnValue(me.promise);
    renderProvider({ getMe });
    screen.getByRole("button", { name: "sign in" }).click();
    await waitFor(() => expect(getMe).toHaveBeenCalledOnce());
    act(() => storeLogin("", { id: 9, username: "new-owner", email: null, is_superuser: false }));
    await act(async () => me.resolve(aUser()));
    expect(screen.getByText("signed in as new-owner")).toBeVisible();
  });
});

/** Retiring a cookie session is immediate; identity is published only after verification. */
describe("auth transition boundaries", () => {
  it("retires the displayed session while logout awaits the server", async () => {
    withStoredSession();
    const logout = Promise.withResolvers<void>();
    renderProvider({ logout: () => logout.promise });
    expect(await screen.findByText("signed in as maker")).toBeVisible();
    await act(async () => screen.getByRole("button", { name: "sign out" }).click());
    expect(screen.getByText("signed out")).toBeVisible();
    await act(async () => logout.resolve());
  });

  it("publishes no provisional identity during login verification", async () => {
    const me = Promise.withResolvers<UserRead>();
    const getMe = vi.fn<AuthApi["getMe"]>().mockReturnValue(me.promise);
    renderProvider({ getMe });
    screen.getByRole("button", { name: "sign in" }).click();
    await waitFor(() => expect(getMe).toHaveBeenCalledOnce());
    expect(window.localStorage.getItem("printstash.user")).toBeNull();
    await act(async () => me.resolve(aUser()));
    expect(screen.getByText("signed in as maker")).toBeVisible();
  });
});

describe("authentication entry lifetime", () => {
  it("preserves the entry form while login verifies identity", async () => {
    const me = Promise.withResolvers<UserRead>();
    const api = stubApi({ getMe: () => me.promise });
    function Entry() {
      const { login } = useAuth();
      const [draft, setDraft] = useState("");
      return (
        <>
          <input
            aria-label="Entry draft"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <button onClick={() => void login("maker", "password").catch(() => {})}>
            Verify entry
          </button>
        </>
      );
    }
    render(
      <AuthProvider boundary="entry" api={api}>
        <Entry />
      </AuthProvider>,
    );
    fireEvent.change(screen.getByLabelText("Entry draft"), { target: { value: "Current entry" } });

    fireEvent.click(screen.getByRole("button", { name: "Verify entry" }));

    expect(screen.getByLabelText("Entry draft")).toHaveValue("Current entry");
    await act(async () => me.resolve(aUser()));
  });

  it("discards a superseded credential response", async () => {
    const token = Promise.withResolvers<Awaited<ReturnType<AuthApi["login"]>>>();
    const api = stubApi({
      login: vi
        .fn<AuthApi["login"]>()
        .mockReturnValueOnce(token.promise)
        .mockResolvedValue({ access_token: "new-token", token_type: "bearer" }),
    });
    render(
      <AuthProvider boundary="entry" api={api}>
        <Probe />
      </AuthProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "sign in" }));
    fireEvent.click(screen.getByRole("button", { name: "sign in" }));
    await screen.findByText("signed in as maker");

    await act(async () => token.resolve({ access_token: "old-token", token_type: "bearer" }));

    expect(api.getMe).toHaveBeenCalledTimes(1);
    expect(getUser()?.username).toBe("maker");
  });

  it("aborts identity verification with its login caller", async () => {
    const caller = new AbortController();
    const me = Promise.withResolvers<UserRead>();
    const api = stubApi({ getMe: vi.fn<AuthApi["getMe"]>().mockReturnValue(me.promise) });
    function Entry() {
      const { login } = useAuth();
      return (
        <button
          onClick={() => void login("maker", "password", false, caller.signal).catch(() => {})}
        >
          Verify entry
        </button>
      );
    }
    render(
      <AuthProvider boundary="entry" api={api}>
        <Entry />
      </AuthProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Verify entry" }));
    await waitFor(() => expect(api.getMe).toHaveBeenCalledTimes(1));

    caller.abort();
    await act(async () => me.resolve(aUser()));

    expect(getUser()).toBeNull();
    expect(vi.mocked(api.getMe).mock.calls[0]?.[0]?.signal?.aborted).toBe(true);
  });

  it("discards an aborted identity refresh", async () => {
    const caller = new AbortController();
    withStoredSession();
    const me = Promise.withResolvers<UserRead>();
    const api = stubApi({
      getMe: vi
        .fn<AuthApi["getMe"]>()
        .mockResolvedValueOnce(aUser())
        .mockReturnValueOnce(me.promise),
    });
    function Entry() {
      const { refresh } = useAuth();
      return (
        <button onClick={() => void refresh(caller.signal).catch(() => {})}>Refresh entry</button>
      );
    }
    render(
      <AuthProvider boundary="entry" api={api}>
        <Entry />
      </AuthProvider>,
    );
    await waitFor(() => expect(api.getMe).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Refresh entry" }));
    await waitFor(() => expect(api.getMe).toHaveBeenCalledTimes(2));

    caller.abort();
    await act(async () => me.reject(new Error("late failure")));

    expect(getUser()?.username).toBe("maker");
  });

  it("aborts bootstrap identity when its provider leaves", async () => {
    withStoredSession();
    const me = Promise.withResolvers<UserRead>();
    const api = stubApi({ getMe: vi.fn<AuthApi["getMe"]>().mockReturnValue(me.promise) });
    const view = render(
      <AuthProvider api={api}>
        <Probe />
      </AuthProvider>,
    );

    view.unmount();
    await act(async () => me.resolve(aUser({ username: "late" })));

    expect(vi.mocked(api.getMe).mock.calls[0]?.[0]?.signal?.aborted).toBe(true);
    expect(getUser()?.username).toBe("maker");
  });
});
