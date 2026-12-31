"use client";

import { createContext, useContext } from "react";
import { type StoredUser } from "@/lib/auth-store";
import { login as apiLogin, logout as apiLogout, getMe } from "@/lib/api";

/**
 * The auth calls the provider makes. Declared as a port so a test (or an
 * embedded surface) can stand the provider up against a stub; production
 * callers get {@link SERVER_AUTH_API}.
 */
export interface AuthApi {
  login: typeof apiLogin;
  logout: typeof apiLogout;
  getMe: typeof getMe;
}

export type ExternalSessionCheck =
  | { phase: "checking" }
  | { phase: "unavailable"; retry: () => void };

export interface AuthState {
  user: StoredUser | null;
  loading: boolean;
  verified?: boolean;
  externalSessionCheck?: ExternalSessionCheck;
  login: (
    username: string,
    password: string,
    remember_me?: boolean,
    signal?: AbortSignal,
  ) => Promise<void>;
  /** Publish the identity confirmed by a successful server response that established a session. */
  establishVerifiedSession: (user: StoredUser) => void;
  logout: () => Promise<void>;
  refresh: (signal?: AbortSignal) => Promise<void>;
}

/**
 * Exported so a test (or a future embedded surface) can supply an auth state
 * directly instead of standing the whole provider up against the API.
 */
export const AuthContext = createContext<AuthState>({
  user: null,
  loading: true,
  login: async () => {},
  establishVerifiedSession: () => {},
  logout: async () => {},
  refresh: async () => {},
});

export function useAuth(): AuthState {
  return useContext(AuthContext);
}
