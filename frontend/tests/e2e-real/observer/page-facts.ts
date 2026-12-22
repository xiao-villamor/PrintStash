import type { Fact, Shown } from "./judge.ts";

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

function libraryFacts(main: Node): Fact[] {
  const cards = matches(
    find(main, "article").flatMap((card) => find(card, "checkbox")),
    /^Select (.*)$/,
  );
  const [total] = matches(find(main, "radio"), /^All ([\d,]+)$/);
  const count = total === undefined ? null : total.replaceAll(",", "");
  return [
    { name: "cards", values: cards, complete: String(cards.length) === count },
    ...(count === null ? [] : [{ name: "total", values: [count], complete: true }]),
    {
      name: "folders",
      values: matches(find(main, "checkbox"), /^Select folder (.*)$/),
      complete: count !== null && !find(main, "button", MORE).length,
    },
  ];
}

function trashFacts(main: Node): Fact[] {
  const complete = !find(main, "button", MORE).length;
  const boxes = find(main, "checkbox");
  return [
    { name: "deleted Models", values: matches(boxes, /^Select deleted model (.*)$/), complete },
    {
      name: "deleted collections",
      values: matches(boxes, /^Select deleted collection (.*)$/),
      complete,
    },
  ];
}

function modelFacts(main: Node): Fact[] {
  const fact = (name: string, values: string[]): Fact => ({ name, values, complete: true });
  const facts: Fact[] = [];
  if (!find(main, "textbox", /^Model name$/).length) {
    const headings = find(main, "heading").filter(({ states }) => states.includes("[level=1]"));
    facts.push(
      fact(
        "name",
        headings.map(({ name }) => name),
      ),
    );
  }
  const [favorite] = find(main, "button", /^(?:Add|Remove) .* (?:to|from) favorites$/);
  if (favorite) facts.push(fact("favorite", [String(favorite.name.startsWith("Remove"))]));
  const [print] = find(main, "tab", /^Print(?: \d+)?$/);
  if (print) facts.push(fact("revisions", [print.name.split(" ")[1] ?? "0"]));
  const description = definition(main, "Description");
  const collection = definition(main, "Collection");
  const tags = definition(main, "Tags");
  if (description) {
    const empty = find(description, "button", /^Add description$/).length > 0;
    facts.push(fact("description", empty ? [] : [wording(description)]));
  }
  if (collection) facts.push(fact("collection", matches(find(collection, "link"), /^(.*)$/)));
  if (tags) facts.push(fact("tags", tagsOf(tags)));
  return facts;
}

const tagsOf = (tags: Node): string[] =>
  tags.children
    .filter(({ role }) => role !== "button")
    .flatMap((child) => (child.children.length ? tagsOf(child) : [wording(child)]))
    .filter(Boolean);

/** What the page at an address tells the user, as far as the observer can read it. */
export function factsOf(address: string, snapshot: string): Shown {
  const page = parse(snapshot);
  const { pathname, searchParams } = new URL(address, "http://page");
  const [main] = find(page, "main");
  const alerts = find(page, "alert").map(wording);
  const place = () => {
    if (!main) return [];
    if (pathname === "/") return libraryFacts(main);
    if (/^\/models\/\d+$/.test(pathname)) return modelFacts(main);
    if (pathname === "/settings" && searchParams.get("section") === "trash")
      return trashFacts(main);
    return [];
  };
  const deep = find(page, "button", /^Include subfolders$/).some(({ states }) =>
    states.includes("[pressed]"),
  );
  return { address, alerts, deep, facts: [...treeFacts(page), ...place()] };
}
