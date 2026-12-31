import { getJson, getUrl, requestApi, jsonHeaders, type GetJsonOptions } from "@/lib/api/request";
import {
  ApiKeyCreateResponse,
  ApiKeyOptions,
  ApiKeyRead,
  AuthProvidersRead,
  CollectionGrantCreate,
  CollectionGrantPage,
  LoginRequest,
  TokenResponse,
  UserAccessOverview,
  UserCreate,
  UserPasswordUpdate,
  UserPrinterAccess,
  UserRead,
  UserUpdate,
} from "@/types";

export function getAuthProviders(options?: GetJsonOptions): Promise<AuthProvidersRead> {
  return getJson<AuthProvidersRead>("/api/v1/auth/providers", options);
}

export function oidcLoginUrl(): string {
  return getUrl("/api/v1/auth/oidc/login");
}

export function login(
  body: LoginRequest,
  options?: { signal?: AbortSignal },
): Promise<TokenResponse> {
  return requestApi<TokenResponse>("/api/v1/auth/login", {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
    signal: options?.signal,
  });
}

export function logout(options?: { signal?: AbortSignal }): Promise<void> {
  return requestApi<void>("/api/v1/auth/logout", {
    method: "POST",
    headers: jsonHeaders(),
    signal: options?.signal,
  });
}

export function getMe(options?: GetJsonOptions): Promise<UserRead> {
  return getJson<UserRead>("/api/v1/auth/me", options);
}

export function saveProfilePhoto(file: File | null): Promise<void> {
  const path = "/api/v1/auth/me/avatar";
  if (!file) return requestApi<void>(path, { method: "DELETE" });
  const body = new FormData();
  body.append("file", file);
  return requestApi<void>(path, { method: "PUT", body });
}

export function listApiKeys(options: GetJsonOptions = {}): Promise<ApiKeyRead[]> {
  return getJson<ApiKeyRead[]>("/api/v1/auth/api-keys", { ...options });
}

export function listAdminUsers(options: GetJsonOptions = {}): Promise<UserRead[]> {
  return getJson<UserRead[]>("/api/v1/admin/users", { ...options });
}

export function readUserAccess(options: GetJsonOptions = {}): Promise<UserAccessOverview> {
  return getJson<UserAccessOverview>("/api/v1/admin/user-access", { ...options });
}

export function listUserCollections(
  id: number,
  cursor: string | null,
  options: GetJsonOptions = {},
): Promise<CollectionGrantPage> {
  const query = cursor === null ? "" : `?${new URLSearchParams({ cursor })}`;
  return getJson<CollectionGrantPage>(`/api/v1/admin/users/${id}/collections${query}`, {
    ...options,
  });
}

export function grantUserCollections(id: number, payload: CollectionGrantCreate): Promise<void> {
  return requestApi<void>(`/api/v1/admin/users/${id}/collections`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function listUserPrinters(
  id: number,
  options: GetJsonOptions = {},
): Promise<UserPrinterAccess[]> {
  return getJson<UserPrinterAccess[]>(`/api/v1/admin/users/${id}/printers`, { ...options });
}

export function createAdminUser(payload: UserCreate): Promise<UserRead> {
  return requestApi<UserRead>("/api/v1/admin/users", {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function updateAdminUser(id: number, payload: UserUpdate): Promise<UserRead> {
  return requestApi<UserRead>(`/api/v1/admin/users/${id}`, {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function resetAdminUserPassword(id: number, payload: UserPasswordUpdate): Promise<UserRead> {
  return requestApi<UserRead>(`/api/v1/admin/users/${id}/password`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function deactivateAdminUser(id: number): Promise<void> {
  return requestApi<void>(`/api/v1/admin/users/${id}`, { method: "DELETE" });
}

export function removeAdminUser(id: number): Promise<void> {
  return requestApi<void>(`/api/v1/admin/users/${id}?remove=true`, { method: "DELETE" });
}

export function createApiKey(name: string, options?: ApiKeyOptions): Promise<ApiKeyCreateResponse> {
  return requestApi<ApiKeyCreateResponse>("/api/v1/auth/api-keys", {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify({ name, ...options }),
  });
}

export function revokeApiKey(id: number): Promise<void> {
  return requestApi<void>(`/api/v1/auth/api-keys/${id}`, { method: "DELETE" });
}
