/** What the observer reads off a page decides its verdicts, so a wrong page must read as wrong. */
import { describe, expect, it } from "vitest";
import {
  compareReload,
  compareShown,
  type Stored,
  type StoredModel,
} from "../e2e-real/observer/judge";
import { factsOf } from "../e2e-real/observer/page-facts";

const model = (id: number, name: string, changes: Partial<StoredModel> = {}): StoredModel => ({
  id,
  name,
  description: "",
  tags: [],
  collection: null,
  favorite: false,
  files: [{ name: `${name}.gcode`, sha256: name }],
  gcodes: 1,
  ...changes,
});
const stored: Stored = {
  models: [
    model(1, "bracket"),
    model(2, 'gear: "big"', {
      collection: "Parts",
      description: "Print: two",
      tags: ["petg", "spare"],
      favorite: true,
      gcodes: 2,
    }),
  ],
  trash: [{ id: 3, name: "clip" }],
  collections: [
    { id: 1, path: "Parts", address: "parts" },
    { id: 2, path: "Parts/Small", address: "parts/small" },
  ],
  trashedCollections: ["Old"],
};

const TREE = `- complementary "Library":
  - button "Hide models in tree"
  - textbox "Filter collections"
  - tree "Library":
    - button "Collapse" [expanded]
    - treeitem "Parts" [level=1]
    - treeitem "Small" [level=2]
    - text: "1"
    - treeitem "bracket" [level=1]
`;
const card = (name: string) => `  - article:
    - checkbox ${JSON.stringify(`Select ${name}`)}
    - link ${JSON.stringify(name)}:
      - /url: /models/1
`;
const ROOT = `${TREE}- main:
  - heading "Library" [level=1]
  - region "Library":
    - checkbox "Select folder Parts"
  - radio "All 1" [checked]
${card("bracket")}`;
const PARTS = `${TREE}- main:
  - heading "Parts" [level=1]
  - checkbox "Select folder Small"
  - radio "All 1" [checked]
  - article:
    - 'checkbox "Select gear: \\"big\\""'
`;
const DETAIL = `${TREE}- main:
  - 'heading "gear: \\"big\\"" [level=1]'
  - 'button "Remove gear: \\"big\\" from favorites"'
  - tab "Print 2"
  - region "Model details":
    - term: Description
    - definition: "Print: two"
    - term: Collection
    - definition:
      - link "Parts":
        - /url: /?c=parts
    - term: Tags
    - definition:
      - text: petg
      - text: spare
      - button "Edit tags for gear"
`;
const TRASH = `${TREE}- main:
  - heading "Trash" [level=1]
  - main:
    - region "Deleted items":
      - checkbox "Select deleted model clip"
      - checkbox "Select deleted collection Old"
`;

const COLLECTION = "/?c=parts&cid=1&type=all&sort=date-desc";
const PAGES = [
  { page: "the Library", address: "/", snapshot: ROOT },
  { page: "a collection", address: COLLECTION, snapshot: PARTS },
  { page: "a Model", address: "/models/2", snapshot: DETAIL },
  { page: "Trash", address: "/settings?section=trash", snapshot: TRASH },
];
const subjects = (address: string, snapshot: string) =>
  compareShown(factsOf(address, snapshot), stored).map(({ subject }) => subject.split(" at ")[0]);

describe("page facts", () => {
  it.each(PAGES)("finds nothing wrong with a right view of $page", ({ address, snapshot }) => {
    expect(subjects(address, snapshot)).toEqual([]);
  });
  it.each([
    { fact: "cards", at: "/", from: "Select bracket", to: "Select bolt" },
    { fact: "total", at: "/", from: "All 1", to: "All 2" },
    { fact: "folders", at: "/", from: "Select folder Parts", to: "Select folder Old" },
    { fact: "tree", at: "/", from: 'treeitem "bracket"', to: 'treeitem "bolt"' },
    { fact: "name", at: "/models/2", from: 'gear: \\"big\\"" [', to: 'gear" [' },
    { fact: "description", at: "/models/2", from: "Print: two", to: "Print: one" },
    { fact: "collection", at: "/models/2", from: 'link "Parts"', to: 'link "Small"' },
    { fact: "tags", at: "/models/2", from: "text: spare", to: "text: pla" },
    { fact: "favorite", at: "/models/2", from: "Remove gear", to: "Add gear" },
    { fact: "revisions", at: "/models/2", from: "Print 2", to: "Print 1" },
    { fact: "deleted Models", at: "/settings?section=trash", from: "model clip", to: "model cap" },
    {
      fact: "deleted collections",
      at: "/settings?section=trash",
      from: "collection Old",
      to: "collection New",
    },
  ])("notices a wrong $fact", ({ fact, at, from, to }) => {
    const { snapshot = "" } = PAGES.find(({ address }) => address === at) ?? {};
    const wrong = snapshot
      .replace(from, to)
      .replace("from favorites", () => (fact === "favorite" ? "to favorites" : "from favorites"));
    expect(wrong).not.toBe(snapshot);
    expect(subjects(at, wrong)).toContain(fact);
  });
  it("notices an absent card although the count is right for the store", () => {
    expect(subjects("/", ROOT.replace(card("bracket"), ""))).toEqual([]);
    expect(subjects("/", ROOT.replace(card("bracket"), "").replace("All 1", "All 0"))).toEqual([
      "cards",
      "total",
    ]);
  });
  it("only limits what a filtered Library may show", () => {
    expect(subjects("/?q=bra", ROOT)).toEqual([]);
    expect(subjects("/?q=bra", ROOT.replace("Select bracket", "Select clip"))).toEqual(["cards"]);
  });
  it("expects the Models of subfolders when the Library includes them", () => {
    const deep = ROOT.replace("All 1", "All 2").replace(
      card("bracket"),
      card("bracket") + card('gear: "big"'),
    );
    expect(subjects("/", deep)).toEqual(["cards", "total"]);
    const pressed = '  - button "Include subfolders" [pressed]\n  - radio';
    expect(subjects("/", deep.replace("  - radio", pressed))).toEqual([]);
    expect(subjects("/", ROOT.replace("  - radio", pressed))).toEqual(["cards", "total"]);
  });
  it("judges nothing behind an open dialog", () => {
    expect(factsOf("/", '- dialog "New collection"').facts).toEqual([]);
  });
  it("does not take a title being edited for a missing name", () => {
    const editing = DETAIL.replace(/ {2}- 'heading.*\n/, '  - textbox "Model name": gear\n');
    expect(subjects("/models/2", editing)).toEqual([]);
  });
  it("reports the alerts of a page", () => {
    const { alerts } = factsOf("/", `${ROOT}  - alert:\n    - text: Could not load\n`);
    expect(alerts).toEqual(["Could not load"]);
  });
  it("compares a reload with what the user had on screen", () => {
    const before = factsOf("/", ROOT);
    expect(compareReload(before, factsOf("/", ROOT))).toEqual([]);
    const after = factsOf("/", ROOT.replace("All 1", "All 2"));
    expect(compareReload(before, after)).toMatchObject([{ kind: "reload-disagrees" }]);
  });
});
