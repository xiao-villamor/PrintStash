import type { Bench } from "../harness/bench.ts";
import type { Installation } from "../harness/installation.ts";
import type { Stored } from "../observer/judge.ts";
import type { Intent, World } from "../observer/world.ts";
import type { Call, StartState } from "./act.ts";
import { actOf, DOMAINS, type Bare, type Step } from "./domains.ts";

export const STARTS: StartState[] = ["lived-in", "stocked", "empty", "workshop", "busy"];

const PASSWORD = "Colleague-of-the-explorer-1";
const NAME = "colleague";

/** What a colleague does before a journey begins. */
export const deletedIn = (start: StartState): Bare[] =>
  DOMAINS.flatMap(({ before }) => before(start));

/** What the start was meant to hold, for the observer to compare before the first step. */
export const givenIn = (start: StartState): Intent[] =>
  DOMAINS.flatMap(({ given }) => given(start));

async function signedIn(api: string, username: string, password: string): Promise<Call> {
  let token = "";
  const call: Call = async (method, path, body = null, more = {}) => {
    const headers = new Headers(more);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (body !== null && !(body instanceof FormData))
      headers.set("Content-Type", "application/json");
    const request: RequestInit = { method, headers };
    if (body !== null) request.body = body;
    const response = await fetch(`${api}/api/v1/${path}`, request);
    if (!response.ok) throw new Error(`${method} ${path} answered ${response.status}`);
    return response;
  };
  const login = await call("POST", "auth/login", JSON.stringify({ username, password }));
  token = (await login.json()).access_token;
  return call;
}

/**
 * A second user of the installation, who works through the public API and never looks at a page.
 *
 * `stock` fills an empty installation and `act` does one step to what is stored.
 */
export async function hireColleague({ api, admin }: Installation, bench: Bench | null = null) {
  if (!admin) throw new Error("The colleague gets an account from the administrator");
  const owner = await signedIn(api, admin.username, admin.password);
  const account = JSON.stringify({ username: NAME, password: PASSWORD });
  const hired = await owner("POST", "admin/users", account);
  const rights = JSON.stringify({ is_superuser: true });
  await owner("PATCH", `admin/users/${(await hired.json()).id}`, rights);
  const call = await signedIn(api, NAME, PASSWORD);

  return {
    act: async (step: Bare, stored: Stored): Promise<void> => {
      const act = actOf(step);
      if (act.does === "look" || !act.byColleague)
        throw new Error(`A colleague cannot ${step.act}`);
      await act.byColleague({ call, stored }, step);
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
