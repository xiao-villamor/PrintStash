import type { Fact } from "./judge.ts";
import type { Node } from "./page-facts.ts";
import { givenName, sentName } from "./workshop-api.ts";

type Reading = { facts: Fact[]; absent: string[]; away?: boolean };
type Find = (node: Node, role: string, name?: RegExp) => Node[];
type Say = (node: Node) => string;

const COUNT = /^(?:(\d+) )?(?:Queued|Active)(?: jobs)?(?: (\d+))?$/;
const REMOTE = /\S*__vault-f\d+-[\da-f]{12}\.\w+/;

const fact = (name: string, values: string[], more: Partial<Fact> = {}): Fact => ({
  name,
  values,
  complete: true,
  ...more,
});

function counted(main: Node, find: Find, word: "Queued" | "Active"): Fact[] {
  const [shown] = find(main, "button", new RegExp(`^(?:\\d+ )?${word}(?: jobs)?(?: \\d+)?$`));
  if (!shown) return [];
  const text = shown.name === word ? shown.text : shown.name;
  const [, before, after] = COUNT.exec(text) ?? [];
  const count = before ?? after;
  return count === undefined ? [] : [fact(`number of ${word.toLowerCase()} prints`, [count])];
}

function readQueue(main: Node, find: Find, say: Say): Reading {
  const counts = [...counted(main, find, "Queued"), ...counted(main, find, "Active")];
  const filtered = find(main, "combobox", /^(?:Printer|Group)$/).some((box) =>
    find(box, "option").some(
      ({ name, states }) => states.includes("[selected]") && !name.startsWith("All "),
    ),
  );
  const [region] = find(main, "region", /^(?:Queued|Active|Recent) print jobs$/);
  if (filtered) return { facts: counts, absent: [] };
  if (!region) return { facts: counts, absent: counts.length ? [] : ["number of queued prints"] };
  const view = region.name.split(" ")[0].toLowerCase();
  const words = find(region, "strong").map((word) => say(word).replace(/ · copy \d+$/, ""));
  const rows = Array.from({ length: Math.floor(words.length / 3) }, (_, at) =>
    words.slice(at * 3, at * 3 + 3),
  ).map(([file, printer, state]) => [sentName(file), printer, state]);
  const values = rows.map(([file, printer, state]) => {
    const shown = ["uploading", "started"].includes(state) ? "printing" : state;
    return `${file} on ${printer}: ${shown}`;
  });
  const order =
    view === "queued" && rows.length
      ? [fact("order of the queue", [rows.map(([file]) => file).join(" > ")], { passing: true })]
      : [];
  return {
    facts: [...counts, fact(`${view} prints`, values, { passing: true }), ...order],
    absent: [],
  };
}

function readFleet(main: Node, find: Find): Reading {
  const cards = find(main, "article").flatMap((card) => {
    const [name] = find(card, "heading", /^/);
    const status = card.children.find(({ role, text }) => role === "text" && text)?.text;
    return name && status ? [`${name.name}: ${status.split(" ")[0]}`] : [];
  });
  const counts = [...counted(main, find, "Queued"), ...counted(main, find, "Active")];
  return { facts: [...counts, fact("printers", cards)], absent: counts.length ? [] : ["printers"] };
}

const AWAY = /\bOffline\b/;
const NOT_YET = /Reconnecting|Connecting|Waiting for printer status/;

function readPrinter(main: Node, find: Find, say: Say): Reading {
  const facts: Fact[] = [];
  const [title] = main.children.flatMap(({ role, text }) => (role === "paragraph" ? [text] : []));
  const status = /^(ready|printing|paused|error|offline)\b/.exec(title ?? "")?.[1];
  if (status) facts.push(fact("status of the printer", [status]));
  const [work] = find(main, "region", /^Current job$/);
  if (work && !NOT_YET.test(say(work))) {
    const remote = work.children.flatMap(({ role, text }) =>
      role === "paragraph" && !/^(?:Up next|Last job)/.test(text)
        ? (REMOTE.exec(text)?.[0] ?? [])
        : [],
    );
    const state = work.children.find(({ role }) => role === "text")?.text ?? "";
    facts.push(
      fact(
        "current print",
        remote.map((file) => `${givenName(file)}: ${state}`),
      ),
    );
  }
  const [history] = find(main, "table", /^Print history$/);
  if (history) {
    const runs = find(history, "row").flatMap((row) => {
      const cells = find(row, "cell");
      if (cells.length < 2) return [];
      const run = say(cells[0]);
      const [title] = find(cells[0], "heading");
      const file =
        /^.* · (\S.*\.\w+)$/.exec(run)?.[1] ??
        REMOTE.exec(run)?.[0] ??
        /^\S.*\.\w+$/.exec(title?.name ?? "")?.[0];
      const [outcome] = say(cells[1]).toLowerCase().split(" ");
      const shown = ["uploading", "started"].includes(outcome) ? "printing" : outcome;
      return file ? [`${givenName(file)}: ${shown}`] : [];
    });
    facts.push(fact("runs of the printer", runs, { complete: runs.length < 20 }));
  }
  const away = status === "offline" || (work !== undefined && AWAY.test(say(work)));
  return { facts, absent: status ? [] : ["status of the printer"], away };
}

/** How to read the page at an address, if it is about printers. */
export function workshopReaderOf(
  pathname: string,
  query: URLSearchParams,
): ((main: Node, find: Find, say: Say) => Reading) | null {
  if (/^\/printers\/\d+$/.test(pathname)) return readPrinter;
  if (pathname !== "/printers") return null;
  const tab = query.get("tab") ?? "fleet";
  if (tab === "queue") return readQueue;
  return tab === "fleet" ? readFleet : null;
}
