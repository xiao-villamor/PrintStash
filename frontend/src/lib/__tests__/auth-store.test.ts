/*
 * The one place the app decides a session is over.
 *
 * Every request goes through the same client, so a token that expired produces a
 * burst of 401s at once — a list page fires half a dozen. If each one triggered
 * the expiry handler the user would get a stack of "session expired" toasts and,
 * worse, a refresh storm. So expiry is latched: the first 401 on an established
 * session ends it, and the rest are absorbed.
 *
 * The inverse matters as much. A *rejected login* is a 401 too, and treating it
 * as an expired session would fire the expiry path for a user who was never
 * signed in — clearing state they do not have and showing them a message about
 * a session instead of about their password.
 *
 * The last case is the security one: the access token never lands anywhere a
 * script can read it. An earlier release kept it in `localStorage`, so this is a
 * regression guard, not a hypothetical.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  consumeSessionExpired,
  emitUnauthorized,
  getToken,
  holdSessionExpiry,
  clearLogin,
  onUnauthorized,
  onAuthChange,
  storeLogin,
  getUser,
  retirePrivateSessionScope,
} from "@/lib/auth-store";

import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

describe("retirePrivateSessionScope", () => {
  it("retires private state without logging out", () => {
    const user = { id: 1, username: "maker", email: null, is_superuser: false };
    storeLogin("", user);
    const version = getSessionVersion();

    retirePrivateSessionScope();

    expect(getUser()).toEqual(user);
    expect(() => requireSessionVersion(version)).toThrow("request_session_changed");
  });
});

describe("expireSession", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("expires an established session once across concurrent 401 responses", () => {
    const listener = vi.fn<() => void>();
    const off = onUnauthorized(listener);
    storeLogin("expired-token", {
      id: 1,
      username: "admin",
      email: null,
      is_superuser: true,
    });

    emitUnauthorized();
    emitUnauthorized();
    emitUnauthorized();

    expect(getToken()).toBeNull();
    expect(listener).toHaveBeenCalledTimes(1);
    expect(consumeSessionExpired()).toBe(true);
    expect(consumeSessionExpired()).toBe(false);
    off();
  });

  it("does not treat a rejected login as an expired session", () => {
    emitUnauthorized();

    expect(consumeSessionExpired()).toBe(false);
  });

  it("never persists a browser-readable access token", () => {
    storeLogin("sensitive-jwt", {
      id: 1,
      username: "admin",
      email: null,
      is_superuser: true,
    });

    expect(localStorage.getItem("printstash.token")).toBeNull();
    expect(sessionStorage.getItem("printstash.token")).toBeNull();
    expect(getToken()).toBeNull();
  });
});

describe("auth change notifications", () => {
  it("ignores unrelated storage events while recognizing cross-tab sessions", () => {
    const listener = vi.fn<() => void>();
    const off = onAuthChange(listener);
    try {
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.locale" }));
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.theme" }));
      expect(listener).not.toHaveBeenCalled();
      window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
      expect(listener).toHaveBeenCalledTimes(1);
      window.dispatchEvent(new StorageEvent("storage", { key: null }));
      expect(listener).toHaveBeenCalledTimes(2);
    } finally {
      off();
    }
    window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
    expect(listener).toHaveBeenCalledTimes(2);
  });
});

/** Storage is metadata persistence, never the session retirement mechanism. */
describe("session retirement", () => {
  it("retires sessions when browser storage is unavailable", () => {
    const changes = vi.fn<() => void>();
    const off = onAuthChange(changes);
    const remove = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });
    try {
      clearLogin();
      expect(changes).toHaveBeenCalledOnce();
    } finally {
      remove.mockRestore();
      off();
    }
  });

  it("retires bootstrap when validated identity changes", () => {
    storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
    const changes = vi.fn<() => void>();
    const off = onAuthChange(changes);
    try {
      storeLogin(
        "",
        { id: 9, username: "new-owner", email: null, is_superuser: false },
        { silent: true },
      );
      expect(changes).toHaveBeenCalledOnce();
    } finally {
      off();
    }
  });

  it("keeps same-session metadata refresh silent", () => {
    storeLogin("", { id: 7, username: "maker", email: null, is_superuser: false });
    const changes = vi.fn<() => void>();
    const off = onAuthChange(changes);
    try {
      storeLogin(
        "",
        { id: 7, username: "maker", email: null, is_superuser: true },
        { silent: true },
      );
      expect(changes).not.toHaveBeenCalled();
    } finally {
      off();
    }
  });
});

/** Persisted browser metadata is a foreign document, never proof of identity. */
describe("persisted identity", () => {
  afterEach(() => vi.restoreAllMocks());

  it.each([
    { label: "null", raw: "null" },
    { label: "array", raw: "[]" },
    { label: "missing id", raw: '{"username":"maker"}' },
    { label: "missing username", raw: '{"id":7}' },
    { label: "fractional id", raw: '{"id":7.5,"username":"maker"}' },
    { label: "truncated JSON", raw: '{"id":7' },
  ])("rejects invalid persisted identity: $label", ({ raw }) => {
    localStorage.setItem("printstash.user", raw);

    expect(getUser()).toBeNull();
  });

  it("continues anonymously when identity storage is blocked", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });

    expect(getUser()).toBeNull();
  });

  it("ignores an inaccessible session expiry notice", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });

    expect(consumeSessionExpired()).toBe(false);
  });
});

describe("holdSessionExpiry", () => {
  const user = { id: 1, username: "admin", email: null, is_superuser: true };

  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    storeLogin("", user);
  });

  it("ends the session a 401 rejected once the hold is released", () => {
    const release = holdSessionExpiry();
    emitUnauthorized();
    expect(getUser()).toEqual(user);

    release();

    expect(getUser()).toBeNull();
    expect(consumeSessionExpired()).toBe(true);
  });

  it("keeps a session nothing rejected", () => {
    holdSessionExpiry()();

    expect(getUser()).toEqual(user);
  });

  it("waits for every hold", () => {
    const first = holdSessionExpiry();
    const second = holdSessionExpiry();
    emitUnauthorized();

    first();
    first();
    expect(getUser()).toEqual(user);
    second();

    expect(getUser()).toBeNull();
  });

  it("spares a session that started during the hold", () => {
    const release = holdSessionExpiry();
    emitUnauthorized();
    storeLogin("", { ...user, id: 2 });

    release();

    expect(getUser()?.id).toBe(2);
  });
});
