import { readStartupPage } from "@/features/workshop-home/entry";

const pages = new Set([
  "/",
  "/home",
  "/search",
  "/inbox",
  "/requests",
  "/printers",
  "/materials",
  "/profiles",
  "/builds",
  "/statistics",
  "/settings",
  "/library/similar",
]);
const detailPath =
  /^\/(?:models|multipart-models|documents|inbox|printers|builds|library\/similar)\/[1-9]\d*\/?$/;
const bedLabelPath = /^\/bed\/[\w-]{16,64}$/;
const actionParams = new Set(["upload", "newcollection", "redirect", "mcp_request"]);

/** Only restorable, read-only app destinations can survive authentication. */
export function signInReturn(href: string | null): string | null {
  if (!href || !href.startsWith("/") || href.startsWith("//")) return null;
  // oxlint-disable-next-line eslint/no-control-regex -- URL normalization can discard control characters.
  if (/[\\\u0000-\u0020\u007f]/.test(href)) return null;
  const rawPath = href.split(/[?#]/, 1)[0]!;
  if (!pages.has(rawPath) && !detailPath.test(rawPath) && !bedLabelPath.test(rawPath)) return null;
  const target = new URL(href, window.location.origin);
  if (target.origin !== window.location.origin) return null;
  for (const key of target.searchParams.keys()) {
    if (actionParams.has(key.toLowerCase())) return null;
  }
  const nested = target.searchParams.getAll("return");
  if (nested.length > 0) {
    if (rawPath === "/") return null;
    const library =
      nested.length === 1 && (nested[0] === "/" || nested[0]?.startsWith("/?"))
        ? signInReturn(nested[0])
        : null;
    if (!library) target.searchParams.delete("return");
  }
  return `${target.pathname}${target.search}${target.hash}`;
}

export function landingAfterSignIn(userId: number, href: string | null) {
  return signInReturn(href) ?? readStartupPage(userId);
}

const OIDC_RETURN = "printstash.oidc-return";
const OIDC_RETURN_MAX_AGE = 10 * 60 * 1000;

export function stageOidcReturn(href: string | null, now = Date.now()) {
  const target = signInReturn(href);
  try {
    if (target) sessionStorage.setItem(OIDC_RETURN, `${now}\n${target}`);
    else sessionStorage.removeItem(OIDC_RETURN);
  } catch {
    // Sign-in remains available without browser storage.
  }
}

export function readOidcReturn(callback: boolean, now = Date.now()) {
  if (!callback) return null;
  try {
    const value = sessionStorage.getItem(OIDC_RETURN);
    if (!value) return null;
    const [stamp, href] = value.split("\n", 2);
    const age = now - Number(stamp);
    return age >= 0 && age < OIDC_RETURN_MAX_AGE ? signInReturn(href ?? null) : null;
  } catch {
    return null;
  }
}

export function clearOidcReturn() {
  try {
    sessionStorage.removeItem(OIDC_RETURN);
  } catch {
    // The browser may refuse storage.
  }
}

// An explicit sign-out retires the user's destination along with their session.
let logoutIntent = false;

export function recordLogoutIntent() {
  logoutIntent = true;
}

export function takeLogoutIntent() {
  const loggedOut = logoutIntent;
  logoutIntent = false;
  return loggedOut;
}
