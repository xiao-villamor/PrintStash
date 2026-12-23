import type { Fact, Shown } from "./judge.ts";
import { workshopReaderOf } from "./workshop-facts.ts";

/** A node of the page's accessibility tree, as Playwright writes it. */
export type Node = { role: string; name: string; states: string; text: string; children: Node[] };

const LINE =
  /^(?<role>[\w-]+)(?: (?<name>"(?:[^"\\]|\\.)*"))?(?<states>(?: \[[^\]]*\])*)(?::(?: (?<text>.*))?)?$/;

const unquoted = (value: string) => {
  if (value.startsWith('"') && value.endsWith('"') && value.length > 1) return JSON.parse(value);
  if (value.startsWith("'") && value.endsWith("'") && value.length > 1)
    return value.slice(1, -1).replaceAll("''", "'");
  return value;
};

function lineOf(content: string): Omit<Node, "children"> {
  const quoted = /^'((?:[^']|'')*)'(:.*)?$/.exec(content);
  const plain = quoted ? quoted[1].replaceAll("''", "'") + (quoted[2] ?? "") : content;
  const { role, name, states, text } = LINE.exec(plain)?.groups ?? {};
  return {
    role: role ?? "unknown",
    name: name ? JSON.parse(name) : "",
    states: states ?? "",
    text: unquoted(text ?? ""),
  };
}

/** Read an accessibility snapshot. */
export function parse(snapshot: string): Node {
  const root: Node = { role: "root", name: "", states: "", text: "", children: [] };
  const open: { indent: number; node: Node }[] = [{ indent: -1, node: root }];
  for (const line of snapshot.split("\n")) {
    const [, spaces, content] = /^( *)- (.*)$/.exec(line) ?? [];
    if (content === undefined || content.startsWith("/")) continue;
    const node: Node = { ...lineOf(content), children: [] };
    while ((open.at(-1)?.indent ?? -1) >= spaces.length) open.pop();
    open.at(-1)?.node.children.push(node);
    open.push({ indent: spaces.length, node });
  }
  return root;
}

function find(node: Node, role: string, name: RegExp = /^/): Node[] {
  return node.children.flatMap((child) => [
    ...(child.role === role && name.test(child.name) ? [child] : []),
    ...find(child, role, name),
  ]);
}

const wording = (node: Node): string =>
  [node.name || node.text, ...node.children.map(wording)].filter(Boolean).join(" ").trim();

const matches = (nodes: Node[], pattern: RegExp) =>
  nodes.flatMap(({ name }) => pattern.exec(name)?.[1] ?? []);

function definition(node: Node, term: string): Node | null {
  for (const [at, child] of node.children.entries()) {
    const next = node.children[at + 1];
    if (child.role === "term" && wording(child) === term && next?.role === "definition")
      return next;
    const inside = definition(child, term);
    if (inside) return inside;
  }
  return null;
}

const MORE = /^\d+ more$|^(?:Show|Load) more/;

function treeFacts(page: Node): Fact[] {
  const [tree] = find(page, "tree", /^Library$/);
  const filter = find(page, "textbox", /^Filter collections$/).some(({ text }) => text !== "");
  if (!tree || filter || !find(tree, "button", /^Collapse$/).length) return [];
  const values = find(tree, "treeitem")
    .filter(({ states }) => states.includes("[level=1]"))
    .map(({ name }) => name);
  const complete = !find(tree, "button", MORE).length;
  const everything = find(page, "button", /^Hide models in tree$/).length > 0;
  return [{ name: everything ? "tree" : "folder tree", values, complete }];
}

const COUNT = /^([\d,]+) models?$/;

const REVISION =
  /^Rev \d+ ((?:.* )?(?:Unmarked|Known good|Needs test|Failed|Archived)(?: Recommended)?) /;

type Reading = { facts: Fact[]; absent: string[]; away?: boolean };

function collectionFacts({ children }: Node): Fact[] {
  const isPart = (role: string, name: string) => (node: Node) =>
    node.role === role && node.name === name;
  const drawn = children.findIndex(
    (node) => isPart("button", "Add tag")(node) || isPart("textbox", "New tag")(node),
  );
  if (drawn < 0) return [];
  const tags = matches(children.slice(0, drawn), /^Remove tag (.*)$/);
  const after = children.slice(drawn + 1);
  const end = after.findIndex(isPart("button", "Edit"));
  const told = after.slice(0, Math.max(end, 0));
  const isPlain = told.length > 0 && told.every(({ role }) => role === "paragraph");
  const isEmpty = after.length > 0 && isPart("button", "Add a description")(after[0]);
  return [
    { name: "collection tags", values: tags, complete: true },
    ...(isPlain || isEmpty
      ? [{ name: "collection description", values: told.map(wording), complete: true }]
      : []),
  ];
}

function readLibrary(main: Node): Reading {
  const cards = matches(
    find(main, "article").flatMap((card) => find(card, "checkbox")),
    /^Select (.*)$/,
  );
  const [total] = matches(find(main, "radio"), /^All ([\d,]+)$/);
  const count = total === undefined ? null : total.replaceAll(",", "");
  const folders = matches(find(main, "checkbox"), /^Select folder (.*)$/);
  const listed = count !== null && !find(main, "button", MORE).length;
  const counts = folders.flatMap((folder) =>
    find(main, "button").flatMap(({ name }) => {
      const held = name.startsWith(`${folder} `) && COUNT.exec(name.slice(folder.length + 1))?.[1];
      return held ? [`${folder} ${held.replaceAll(",", "")}`] : [];
    }),
  );
  const facts = [
    ...collectionFacts(main),
    { name: "cards", values: cards, complete: String(cards.length) === count },
    ...(count === null ? [] : [{ name: "total", values: [count], complete: true }]),
    { name: "folders", values: folders, complete: listed },
    { name: "folder counts", values: counts, complete: listed && counts.length === folders.length },
  ];
  const absent = [
    ...(count === null ? ["total"] : []),
    ...(cards.length || count === "0" ? [] : ["cards"]),
  ];
  return { facts, absent };
}

function readTrash(main: Node): Reading {
  const complete = !find(main, "button", MORE).length;
  const boxes = find(main, "checkbox", /^Select deleted /);
  const empty = find(main, "region", /^Deleted items$/).some((region) =>
    /\bis empty\b/.test(wording(region)),
  );
  if (!boxes.length && !empty)
    return { facts: [], absent: ["deleted Models", "deleted collections"] };
  const facts = [
    { name: "deleted Models", values: matches(boxes, /^Select deleted model (.*)$/), complete },
    {
      name: "deleted collections",
      values: matches(boxes, /^Select deleted collection (.*)$/),
      complete,
    },
  ];
  return { facts, absent: [] };
}

function readModel(main: Node): Reading {
  const fact = (name: string, values: string[]): Fact => ({ name, values, complete: true });
  const facts: Fact[] = [];
  const editing = find(main, "textbox", /^Model name$/).length > 0;
  const titles = find(main, "heading")
    .filter(({ states }) => states.includes("[level=1]"))
    .map(({ name }) => name);
  const [favorite] = find(main, "button", /^(?:Add|Remove) .* (?:to|from) favorites$/);
  if (favorite) facts.push(fact("favorite", [String(favorite.name.startsWith("Remove"))]));
  const [print] = find(main, "tab", /^Print(?: \d+)?$/);
  if (!editing && titles.length && (favorite || print)) facts.unshift(fact("name", titles));
  if (print) facts.push(fact("revisions", [print.name.split(" ")[1] ?? "0"]));
  const description = definition(main, "Description");
  const collection = definition(main, "Collection");
  const tags = definition(main, "Tags");
  if (description) {
    const empty = find(description, "button", /^Add description$/).length > 0;
    facts.push(fact("description", empty ? [] : [wording(description)]));
  }
  if (collection) facts.push(fact("collection", matches(find(collection, "link"), /^(.*)$/)));
  if (tags) facts.push(fact("tags", tagsOf(tags).flatMap(wordsIn)));
  const source = definition(main, "Source");
  if (source) facts.push(fact("source", find(source, "link").length ? ["linked"] : []));
  const [revisions] = find(main, "list", /^Revisions$/);
  if (revisions) {
    const states = matches(find(revisions, "button"), REVISION);
    facts.push({
      name: "revision states",
      values: states,
      complete: !find(main, "button", MORE).length,
    });
  }
  const elsewhere = find(main, "tab").some(
    ({ name, states }) => name !== "Overview" && states.includes("[selected]"),
  );
  const absent = [
    ...(editing ? [] : ["name"]),
    "favorite",
    "revisions",
    ...(elsewhere ? [] : ["description", "collection", "tags"]),
  ].filter((name) => !facts.some((one) => one.name === name));
  return { facts, absent };
}

const wordsIn = (text: string) => text.split(/\s+/).filter(Boolean);

const tagsOf = (tags: Node): string[] =>
  tags.children
    .filter(({ role }) => !["button", "alert"].includes(role))
    .flatMap((child) => (child.children.length ? tagsOf(child) : [wording(child)]))
    .filter(Boolean);

const BLANK: Node = { role: "main", name: "", states: "", text: "", children: [] };

function readerOf(pathname: string, query: URLSearchParams) {
  if (pathname === "/") return readLibrary;
  if (/^\/models\/\d+$/.test(pathname)) return readModel;
  if (pathname === "/settings" && query.get("section") === "trash") return readTrash;
  const read = workshopReaderOf(pathname, query);
  return read && ((main: Node) => read(main, find, wording));
}

/** What the page at an address tells the user, as far as the observer can read it. */
export function factsOf(address: string, snapshot: string): Shown {
  const page = parse(snapshot);
  const { pathname, searchParams } = new URL(address, "http://page");
  const [main] = find(page, "main");
  const alerts = find(page, "alert").map(wording).filter(Boolean);
  const covered =
    !main && ["dialog", "alertdialog", "menu"].some((role) => find(page, role).length);
  const reader = readerOf(pathname, searchParams);
  const { facts, absent, away }: Reading =
    reader && !covered ? reader(main ?? BLANK) : { facts: [], absent: [] };
  const deep = find(page, "button", /^Include subfolders$/).some(({ states }) =>
    states.includes("[pressed]"),
  );
  const told = [...treeFacts(page), ...(main ? facts : [])];
  return { address, alerts, deep, absent, away, facts: told };
}
