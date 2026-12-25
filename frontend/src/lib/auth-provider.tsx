"use client";

import { ApiError, isConnectionFailure } from "@/lib/errors";
import { whenServerReturns } from "@/lib/events";
import { RECOVERY_LIMIT } from "@/lib/read-recovery";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  getUser,
  isLoggedIn,
  storeLogin,
  clearLogin,
  onAuthChange,
  type StoredUser,
} from "@/lib/auth-store";
import { login as apiLogin, logout as apiLogout, getMe } from "@/lib/api";
import { AuthContext, type AuthApi, type ExternalSessionCheck } from "@/lib/auth-context";
import {
  getSessionVersion,
  requireSessionVersion,
  withSessionRequest,
  type SessionRequest,
} from "@/lib/session-transport";
import { recordLogoutIntent } from "@/features/auth/return-destination";
import { markStartup } from "@/lib/startup-timing";

const SERVER_AUTH_API: AuthApi = { login: apiLogin, logout: apiLogout, getMe };

/**
 * A server error or a dropped connection says nothing about the session: keep the
 * person signed in and let the caller offer a retry, instead of throwing them to
 * the login page. Only a definite 401/403-style answer ends the session.
 */
function isTransientAuthFailure(error: Error): boolean {
  if (error instanceof ApiError) return error.status >= 500;
  return error instanceof TypeError;
}

export function AuthProvider({
  children,
  api = SERVER_AUTH_API,
  boundary = "private",
}: {
  children: React.ReactNode;
  api?: AuthApi;
  boundary?: "private" | "entry";
}) {
  const version = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [user, setUser] = useState<StoredUser | null>(null);
  const [verifiedVersion, setVerifiedVersion] = useState<number | null>(null);
  const [externalSessionCheck, setExternalSessionCheck] = useState<ExternalSessionCheck>();
  const [observedVersion, setObservedVersion] = useState(getSessionVersion);
  // Only a stored login has a session worth confirming with `getMe`; with no
  // stored login there is nothing to await, so the provider is ready at once.
  const [loading, setLoading] = useState(isLoggedIn);

  const epoch = useRef(0);
  const identityProbe = useRef<AbortController | null>(null);
  const active = useRef(new Set<AbortController>());
  const run = useCallback(
    async <T,>(operation: (request: SessionRequest) => Promise<T>, signal?: AbortSignal) => {
      const controller = new AbortController();
      const cancel = () => controller.abort(signal?.reason);
      if (signal?.aborted) cancel();
      else signal?.addEventListener("abort", cancel, { once: true });
      active.current.add(controller);
      try {
        return await withSessionRequest(operation, controller.signal);
      } finally {
        active.current.delete(controller);
        signal?.removeEventListener("abort", cancel);
      }
    },
    [],
  );

  useEffect(() => {
    epoch.current++;
    const dispose = () => {
      epoch.current++;
      for (const controller of active.current)
        controller.abort(new DOMException("auth_provider_disposed", "AbortError"));
    };
    function verifyStoredSession(hint: StoredUser, external = false, attempt = 0) {
      identityProbe.current?.abort();
      const current = new AbortController();
      identityProbe.current = current;
      const checkingVersion = getSessionVersion();
      const isCurrent = () =>
        identityProbe.current === current &&
        !current.signal.aborted &&
        getSessionVersion() === checkingVersion;
      if (external) {
        setUser(null);
        setLoading(true);
        setExternalSessionCheck({ phase: "checking" });
      }
      void run((request) => api.getMe({ signal: request.signal }), current.signal)
        .then((u) => {
          if (!isCurrent()) return;
          const stored: StoredUser = {
            id: u.id,
            username: u.username,
            email: u.email,
            is_superuser: u.is_superuser,
          };
          // An authoritative correction may publish a local identity event.
          // Finish ownership of this probe before publishing that event.
          identityProbe.current = null;
          storeLogin("", stored, { silent: true });
          markStartup("session-validated");
          setUser(stored);
          setObservedVersion(getSessionVersion());
          setVerifiedVersion(getSessionVersion());
          if (external) setExternalSessionCheck(undefined);
          setLoading(false);
        })
        .catch((error: Error) => {
          if (!isCurrent()) return;
          if (isConnectionFailure(error) && attempt < RECOVERY_LIMIT) {
            const stopWaiting = whenServerReturns(() =>
              verifyStoredSession(hint, external, attempt + 1),
            );
            current.signal.addEventListener("abort", stopWaiting);
          }
          if (external && isTransientAuthFailure(error)) {
            // The failed probe owns this retry until another attempt or a
            // session event replaces it. Storage never supplies private identity.
            setExternalSessionCheck({
              phase: "unavailable",
              retry: () => {
                if (isCurrent()) verifyStoredSession(hint, true);
              },
            });
            setLoading(false);
            return;
          }
          if (isTransientAuthFailure(error)) {
            setUser(hint);
            setLoading(false);
            return;
          }
          identityProbe.current = null;
          clearLogin();
        });
    }

    const off = onAuthChange((source) => {
      identityProbe.current?.abort();
      identityProbe.current = null;
      const stored = getUser();
      setObservedVersion(getSessionVersion());
      setVerifiedVersion(null);
      if (source === "storage" && stored) verifyStoredSession(stored, true);
      else {
        setExternalSessionCheck(undefined);
        setLoading(false);
        setUser(stored);
      }
    });
    const initial = getUser();
    if (initial) verifyStoredSession(initial);

    return () => {
      identityProbe.current?.abort();
      identityProbe.current = null;
      off();
      dispose();
    };
  }, [api, run]);

  const establishVerifiedSession = useCallback((stored: StoredUser) => {
    // Publishing the new identity retires the previous session synchronously.
    // Mark the resulting version verified after the store's change handlers run.
    storeLogin("", stored);
    const currentVersion = getSessionVersion();
    setUser(stored);
    setObservedVersion(currentVersion);
    setVerifiedVersion(currentVersion);
  }, []);

  const login = useCallback(
    async (
      username: string,
      password: string,
      remember_me: boolean = false,
      signal?: AbortSignal,
    ) => {
      if (signal?.aborted) throw signal.reason;
      clearLogin();
      setUser(null);
      const version = getSessionVersion();
      const started = epoch.current;
      try {
        const me = await run(async (request) => {
          await api.login({ username, password, remember_me }, { signal: request.signal });
          request.assertCurrent();
          const me = await api.getMe({ signal: request.signal });
          request.assertCurrent();
          return me;
        }, signal);
        requireSessionVersion(version);
        if (signal?.aborted) throw signal.reason;
        if (started !== epoch.current)
          throw new DOMException("auth_provider_disposed", "AbortError");
        establishVerifiedSession({
          id: me.id,
          username: me.username,
          email: me.email,
          is_superuser: me.is_superuser,
        });
      } catch (error) {
        if (
          version === getSessionVersion() &&
          !signal?.aborted &&
          started === epoch.current &&
          !(error instanceof Error && error.name === "AbortError")
        )
          clearLogin();
        throw error;
      }
    },
    [api, establishVerifiedSession, run],
  );

  const logout = useCallback(async () => {
    recordLogoutIntent();
    clearLogin();
    setUser(null);
    await run((request) => api.logout({ signal: request.signal }));
  }, [api, run]);

  const refresh = useCallback(
    async (signal?: AbortSignal) => {
      const version = getSessionVersion();
      const started = epoch.current;
      try {
        const me = await run((request) => api.getMe({ signal: request.signal }), signal);
        requireSessionVersion(version);
        if (signal?.aborted) throw signal.reason;
        if (started !== epoch.current)
          throw new DOMException("auth_provider_disposed", "AbortError");
        const stored: StoredUser = {
          id: me.id,
          username: me.username,
          email: me.email,
          is_superuser: me.is_superuser,
        };
        identityProbe.current?.abort();
        identityProbe.current = null;
        setExternalSessionCheck(undefined);
        storeLogin("", stored, { silent: true });
        setLoading(false);
        setUser(stored);
        setObservedVersion(getSessionVersion());
        setVerifiedVersion(getSessionVersion());
      } catch (error) {
        if (
          version === getSessionVersion() &&
          !signal?.aborted &&
          started === epoch.current &&
          !(error instanceof Error && error.name === "AbortError") &&
          !(error instanceof Error && isTransientAuthFailure(error))
        ) {
          clearLogin();
          setUser(null);
        }
        throw error;
      }
    },
    [api, run],
  );

  return (
    <AuthContext.Provider
      key={boundary === "private" ? `private:${version}` : "entry"}
      value={{
        user: observedVersion === version ? user : null,
        loading: observedVersion !== version || loading,
        verified: verifiedVersion === version,
        externalSessionCheck: observedVersion === version ? externalSessionCheck : undefined,
        login,
        establishVerifiedSession,
        logout,
        refresh,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}
