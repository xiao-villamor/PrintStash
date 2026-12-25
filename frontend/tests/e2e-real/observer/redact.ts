const HIDDEN = "[hidden]";
const CREDENTIAL =
  /([\w-]*(?:authorization|cookie|set-cookie|password|passwd|secret|token|ticket|csrf|api[-_]?key|session))(["']?\s*[:=]\s*["']?)(?:(?:Bearer|Basic)\s+)?[^\s"',;&}]+/gi;
const BEARER = /\b(Bearer|Basic)\s+[\w.~+/=-]+/gi;
const SIGNED = /\beyJ[\w-]*(?:\.[\w-]*){1,2}/g;
const QUERY = /([?&][\w.[\]-]+=)[^&\s"'#)]+/g;
const OPAQUE = /(?<=\/)(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{20,}/g;
const USER_INFO = /(\w+:\/\/)[^\s/@]+@/g;

/** Remove credentials, cookies and tokens from text before it is kept. */
export function redact(text: string, secrets: readonly string[] = []): string {
  const known = secrets.filter(Boolean).reduce((left, secret) => {
    const forms = [secret, encodeURIComponent(secret)];
    return forms.reduce((shown, form) => shown.replaceAll(form, HIDDEN), left);
  }, text);
  return known
    .replace(CREDENTIAL, `$1$2${HIDDEN}`)
    .replace(BEARER, `$1 ${HIDDEN}`)
    .replace(SIGNED, HIDDEN)
    .replace(USER_INFO, `$1${HIDDEN}@`)
    .replace(QUERY, `$1${HIDDEN}`)
    .replace(OPAQUE, HIDDEN);
}
