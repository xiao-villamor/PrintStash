import { ROLES } from "./people.ts";
import type { Role } from "./world.ts";

/** The view could not be read, for a reason that says nothing about the product. */
export class Unreachable extends Error {}
class SignedOut extends Unreachable {}
/** The product answered that its user may not have this. */
class NotAllowed extends Unreachable {}
/** The product is running and what it returned cannot be right. */
export class ReadFailed extends Error {}
/** The product answered a read with an error. */
export class ErrorAnswered extends ReadFailed {
  readonly status: number;
  constructor(pathname: string, status: number) {
    super(`${pathname} answered ${status}`);
    this.status = status;
  }
}

const PAGE = 200;
const READ_TIMEOUT_MS = 15_000;
const [FORBIDDEN, NOT_FOUND, TOO_MANY] = [403, 404, 429];
const COMPUTERS = "192.0.2";

/**
 * Fetch from a service. A read that is not answered in time is asked for once more, because a
 * busy machine explains one. A service that does not answer then either is unreachable.
 */
export async function reach(
  url: string,
  init: RequestInit = {},
  patienceMs = READ_TIMEOUT_MS,
): Promise<Response> {
  const { pathname } = new URL(url);
  const ask = () => fetch(url, { ...init, signal: AbortSignal.timeout(patienceMs) });
  const askAgain = (error: Error) => {
    if (error.name !== "TimeoutError" || init.method) throw error;
    return ask();
  };
  let response: Response;
  try {
    response = await ask().catch(askAgain);
  } catch (error) {
    throw new Unreachable(`${pathname} did not answer`, { cause: error });
  }
  if (response.status === 401) throw new SignedOut(`${pathname} refused the observer: 401`);
  if (response.status === FORBIDDEN)
    throw new NotAllowed(`${pathname} refused the observer: ${FORBIDDEN}`);
  if (response.status === TOO_MANY)
    throw new Unreachable(`${pathname} refused the observer: ${TOO_MANY}`);
  if (!response.ok) throw new ErrorAnswered(pathname, response.status);
  return response;
}

/** The name and password of somebody. */
export type Account = { username: string; password: string };

/** The role that the product names, which must be one of those that it documents. */
export function roleRead(value: string): Role {
  const role = ROLES.find((one) => one === value);
  if (!role) throw new ReadFailed(`${value} is no role`);
  return role;
}

/**
 * What a client adds to a request to come from a computer of its own, given its number. The
 * product counts sign-ins by address, and its users do not all sit at the one of the browser.
 */
export const fromComputer = (number: number) => ({ "X-Forwarded-For": `${COMPUTERS}.${number}` });

/** Somebody with an account, and the session they have already. */
export type Member = Account & { token: string };

type Keeping = { patienceMs?: number; secrets: string[] };

/**
 * Sign in to the public API, or go on with a session that somebody `held`.
 *
 * `opened` asks for something that may be closed to its user. Only the answers 403 and 404 say
 * that it is: any other error is a failure of the product, and says nothing about their rights.
 */
export async function openSession(
  api: string,
  { username, password }: Account,
  { patienceMs, secrets, at, token: held }: Keeping & { at: number; token?: string },
) {
  secrets.push(password);
  const signIn = async (): Promise<string> => {
    const login = await reach(`${api}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...fromComputer(at) },
      body: JSON.stringify({ username, password }),
    });
    const { access_token: token }: { access_token: string } = await login.json();
    secrets.push(token);
    return token;
  };
  if (held) secrets.push(held);
  let session = held ? Promise.resolve(held) : signIn();
  await session;
  const read = async (path: string) => {
    const used = session;
    const ask = async (token: string) =>
      reach(`${api}/api/v1/${path}`, { headers: { Authorization: `Bearer ${token}` } }, patienceMs);
    try {
      return await ask(await used);
    } catch (error) {
      if (!(error instanceof SignedOut)) throw error;
      if (session === used) session = signIn();
      return ask(await session);
    }
  };
  const json = async <T>(path: string): Promise<T> => (await read(path)).json();
  const all = async <T>(path: string): Promise<T[]> => {
    const entries: T[] = [];
    for (;;) {
      const page = await json<T[]>(`${path}?limit=${PAGE}&offset=${entries.length}`);
      if (!Array.isArray(page)) throw new ReadFailed(`${path} answered no list`);
      entries.push(...page);
      if (page.length < PAGE) return entries;
    }
  };

  const opened = async (path: string): Promise<Response | null> => {
    try {
      return await read(path);
    } catch (error) {
      const isClosed =
        error instanceof NotAllowed ||
        (error instanceof ErrorAnswered && error.status === NOT_FOUND);
      if (isClosed) return null;
      throw error;
    }
  };
  return { read, json, all, opened };
}

export type Session = Awaited<ReturnType<typeof openSession>>;
