import { getUser } from "@/lib/auth-store";

/** A content-versioned artifact URL (`?v=<digest>`): its bytes never change. */
function isVersioned(path: string): boolean {
  return /[?&]v=[^&]/.test(path);
}

/**
 * The URL a versioned artifact is cached under for the signed-in account, or
 * null when it is unversioned or no account is known.
 *
 * The browser HTTP cache is keyed by URL, and the server keeps a versioned
 * thumbnail for a day without revalidation only when `account` names the
 * session's user. Scoping the URL keeps the next account on a shared browser
 * from reusing these bytes without asking the server, which replaced
 * Clear-Site-Data at sign-in and sign-out (#802). Every way a thumbnail is
 * requested (`<img src>` and fetch) must use the same URL to share the cache.
 */
export function accountCachePath(path: string): string | null {
  if (!isVersioned(path)) return null;
  const account = getUser()?.id;
  return account === undefined ? null : `${path}&account=${account}`;
}
