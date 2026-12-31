import type { Bench } from "../harness/bench.ts";
import type { Installation } from "../harness/installation.ts";
import { fromComputer, type Member } from "../observer/session.ts";
import type { Stored } from "../observer/judge.ts";
import { allows, personIn, roleIn } from "../observer/people.ts";
import type { Intent, World } from "../observer/world.ts";
import type { Call, StartState } from "./act.ts";
import { actOf, DOMAINS, type Bare, type Step } from "./domains.ts";
import { PEOPLE } from "./people/steps.ts";

export const STARTS: StartState[] = ["lived-in", "stocked", "empty", "workshop", "busy"];

const PASSWORD = "Colleague-of-the-explorer-1";
const NAME = "colleague";

/** What a colleague does before a journey begins. */
export const deletedIn = (start: StartState): Bare[] =>
  DOMAINS.flatMap(({ before }) => before(start));

/** What the start was meant to hold, for the observer to compare before the first step. */
export const givenIn = (start: StartState): Intent[] =>
  DOMAINS.flatMap(({ given }) => given(start));

const SIGNED_OUT = 401;
const COMPUTER = 100;

async function signedIn(api: string, username: string, password: string) {
  let token = "";
  const ask: Call = async (method, path, body = null, more = {}) => {
    const headers = new Headers(more);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (body !== null && !(body instanceof FormData))
      headers.set("Content-Type", "application/json");
    const request: RequestInit = { method, headers };
    if (body !== null) request.body = body;
    return fetch(`${api}/api/v1/${path}`, request);
  };
  const signIn = async () => {
    const account = JSON.stringify({ username, password });
    const computer = fromComputer(COMPUTER + [NAME, ...PEOPLE].indexOf(username));
    token = "";
    const login = await ask("POST", "auth/login", account, computer);
    if (!login.ok) throw new Error(`The sign-in of ${username} answered ${login.status}`);
    token = (await login.json()).access_token;
  };
  const call: Call = async (method, path, body, more) => {
    let response = await ask(method, path, body, more);
    if (response.status === SIGNED_OUT) {
      await signIn();
      response = await ask(method, path, body, more);
    }
    if (!response.ok) throw new Error(`${method} ${path} answered ${response.status}`);
    return response;
  };
  await signIn();
  return { token, call };
}

const needsOf = (step: Bare, world: World) =>
  DOMAINS.flatMap((domain) => domain.needs(step, world));

/** Whether the person at the browser may do a step. An administrator may do everything. */
export function isAllowed(step: Bare, whole: World): boolean {
  const person = personIn(whole);
  if (!person) return true;
  const act = actOf(step);
  if (act.does === "change" && act.isAdministrators) return false;
  return needsOf(step, whole).every(({ collection, role }) =>
    allows(roleIn(person.grants, collection), role),
  );
}

/**
 * How a colleague takes away the right to do a step from the person at the browser, who may go
 * on looking. It is null if that takes more than one change.
 */
export function barringOf(step: Bare, whole: World): Bare | null {
  const person = personIn(whole);
  if (!person || !isAllowed(step, whole)) return null;
  for (const { collection, role } of needsOf(step, whole)) {
    if (role === "view") continue;
    const enough = person.grants.filter((grant) => allows(roleIn([grant], collection), role));
    const [{ collection: at, deep }] = enough;
    if (enough.length === 1)
      return { act: "grant", person: person.name, collection: at, role: "view", deep };
  }
  return null;
}

/**
 * A second user of the installation, who works through the public API and never looks at a page.
 *
 * `stock` fills an empty installation and `act` does one step to what is stored. `people` are the
 * accounts of the others, who may do nothing before somebody lets them.
 */
export async function hireColleague({ api, admin }: Installation, bench: Bench | null = null) {
  if (!admin) throw new Error("The colleague gets an account from the administrator");
  const { call: owner } = await signedIn(api, admin.username, admin.password);
  const account = JSON.stringify({ username: NAME, password: PASSWORD });
  const hired = await owner("POST", "admin/users", account);
  const rights = JSON.stringify({ is_superuser: true });
  await owner("PATCH", `admin/users/${(await hired.json()).id}`, rights);
  const people = await Promise.all(
    PEOPLE.map(async (username) => {
      await owner("POST", "admin/users", JSON.stringify({ username, password: PASSWORD }));
      return { username, password: PASSWORD, ...(await signedIn(api, username, PASSWORD)) };
    }),
  );
  const { call } = await signedIn(api, NAME, PASSWORD);
  const as = (name: string): Call => {
    const person = people.find(({ username }) => username === name);
    if (!person) throw new Error(`Nobody called ${name} has an account`);
    return person.call;
  };

  return {
    people: people.map(({ username, password, token }): Member => ({ username, password, token })),
    act: async (step: Bare, stored: Stored): Promise<void> => {
      const act = actOf(step);
      if (act.does === "look" || !act.byColleague)
        throw new Error(`A colleague cannot ${step.act}`);
      await act.byColleague({ call, stored, as }, step);
    },
    stock: async (start: StartState): Promise<void> => {
      for (const domain of DOMAINS) await domain.stock(call, start, bench);
    },
  };
}

export type Colleague = Awaited<ReturnType<typeof hireColleague>>;

/** What a colleague changes in a thing while its user edits it: something the user does not. */
export function overtakingOf(step: Step, world: Pick<World, "models">): Bare | null {
  if (step.trouble !== "overtaken" || "step" in step) return null;
  const act = actOf(step);
  return act.does === "change" ? (act.overtaking?.(step, world) ?? null) : null;
}
