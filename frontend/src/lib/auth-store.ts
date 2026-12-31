/**
 * Browser auth metadata store. Access JWTs live only in an HttpOnly cookie.
 *
 * The React AuthContext and API client consume this module instead of
 * touching localStorage directly. Events drive cross-component sync.
 */

const TOKEN_KEY = "printstash.token";
const USER_KEY = "printstash.user";
const LEGACY_TOKEN_KEY = "nexus3d.token";
const LEGACY_USER_KEY = "nexus3d.user";
const AUTH_EVENT = "printstash:auth-changed";
const UNAUTH_EVENT = "printstash:unauthorized";
const SESSION_EXPIRED_KEY = "printstash.session-expired";

export interface StoredUser {
  id: number;
  username: string;
  email: string | null;
  is_superuser: boolean;
  avatar_version?: string | null;
}

function isBrowser(): boolean {
  return "window" in globalThis;
}

let expiryHolds = 0;
let heldExpiry = false;

function emit() {
  heldExpiry = false;
  if (isBrowser()) window.dispatchEvent(new Event(AUTH_EVENT));
}

export function getToken(): string | null {
  return null;
}

/**
 * Decode the persisted user blob. localStorage is writable by anything running
 * on the origin, so the stored JSON is a foreign document until decoded here;
 * a blob missing the identity fields yields null rather than a half-built user.
 */
function parseStoredUser(raw: string): StoredUser | null {
  const candidate: unknown = JSON.parse(raw);
  if (!(candidate instanceof Object) || !("id" in candidate) || !("username" in candidate)) {
    return null;
  }
  const id = Number(candidate.id);
  if (!Number.isInteger(id)) return null;
  const user: StoredUser = {
    id,
    username: String(candidate.username),
    email: "email" in candidate && candidate.email !== null ? String(candidate.email) : null,
    is_superuser: "is_superuser" in candidate && candidate.is_superuser === true,
  };
  if ("avatar_version" in candidate) {
    const version = String(candidate.avatar_version);
    if (/^[a-f0-9]{32}$/.test(version)) user.avatar_version = version;
  }
  return user;
}

export function getUser(): StoredUser | null {
  if (!isBrowser()) return null;
  try {
    const raw = localStorage.getItem(USER_KEY) ?? localStorage.getItem(LEGACY_USER_KEY);
    return raw ? parseStoredUser(raw) : null;
  } catch {
    return null;
  }
}

export function isLoggedIn(): boolean {
  return !!getUser();
}

export function storeLogin(token: string, user: StoredUser, options?: { silent?: boolean }): void {
  if (!isBrowser()) return;
  const previous = getUser();
  try {
    // The backend also sets the access JWT as an HttpOnly SameSite cookie.
    // Never persist the response token where injected JavaScript can read it.
    void token;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.setItem(USER_KEY, JSON.stringify(user));
    localStorage.removeItem(LEGACY_TOKEN_KEY);
    localStorage.removeItem(LEGACY_USER_KEY);
    // `silent` persists the latest user without broadcasting an identity
    // change. The auth-changed event makes the API layer wipe the whole query
    // cache (so one user's data never leaks to the next); the bootstrap/refresh
    // getMe may refresh the same identity without nuking freshly-loaded reads.
    // A different verified id always retires the old session.
  } catch {
    /* Storage is optional metadata; session retirement still happens below. */
  }
  if (!options?.silent || previous?.id !== user.id) emit();
}

export function clearLogin(): void {
  if (!isBrowser()) return;
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    localStorage.removeItem(LEGACY_TOKEN_KEY);
    localStorage.removeItem(LEGACY_USER_KEY);
  } catch {
    /* ignore */
  }
  emit();
}

/** Retire private requests and UI after an authoritative permission change. */
export function retirePrivateSessionScope(): void {
  emit();
}

export function onAuthChange(cb: (source: "local" | "storage") => void): () => void {
  if (!isBrowser()) return () => {};
  const handler = (event: Event) => {
    if (
      event instanceof StorageEvent &&
      event.key !== null &&
      event.key !== USER_KEY &&
      event.key !== LEGACY_USER_KEY
    )
      return;
    cb(event instanceof StorageEvent ? "storage" : "local");
  };
  window.addEventListener(AUTH_EVENT, handler);
  window.addEventListener("storage", handler);
  return () => {
    window.removeEventListener(AUTH_EVENT, handler);
    window.removeEventListener("storage", handler);
  };
}

export function emitUnauthorized(): void {
  if (!isBrowser()) return;
  // Login failures also return 401. Only expire an established session, and
  // clear it before broadcasting so concurrent failed requests become no-ops.
  if (!isLoggedIn()) return;
  if (expiryHolds > 0) {
    heldExpiry = true;
    return;
  }
  try {
    sessionStorage.setItem(SESSION_EXPIRED_KEY, "1");
  } catch {
    /* ignore */
  }
  clearLogin();
  window.dispatchEvent(new Event(UNAUTH_EVENT));
}

/**
 * Keep a rejected session on screen until the returned release runs.
 *
 * Restoring a backup ends every session while its own request is still open.
 * Ending it here at once would abort that request and hide its outcome.
 */
export function holdSessionExpiry(): () => void {
  let holding = true;
  expiryHolds += 1;
  return () => {
    if (!holding) return;
    holding = false;
    expiryHolds -= 1;
    if (expiryHolds === 0 && heldExpiry) emitUnauthorized();
  };
}

export function consumeSessionExpired(): boolean {
  if (!isBrowser()) return false;
  try {
    const expired = sessionStorage.getItem(SESSION_EXPIRED_KEY) === "1";
    sessionStorage.removeItem(SESSION_EXPIRED_KEY);
    return expired;
  } catch {
    return false;
  }
}

export function onUnauthorized(cb: () => void): () => void {
  if (!isBrowser()) return () => {};
  const handler = () => cb();
  window.addEventListener(UNAUTH_EVENT, handler);
  return () => window.removeEventListener(UNAUTH_EVENT, handler);
}
