/** What the observer reads off a page decides its verdicts, so a wrong page must read as wrong. */
import { describe, expect, it } from "vitest";
import {
  compareReload,
  compareShown,
  type Stored,
  type StoredDocument,
  type StoredModel,
} from "../e2e-real/observer/judge";
import { factsOf } from "../e2e-real/observer/page-facts";
import type { Mark, Role } from "../e2e-real/observer/world";

const model = (id: number, name: string, changes: Partial<StoredModel> = {}): StoredModel => ({
  id,
  name,
  description: "",
  tags: [],
  collection: null,
  favorite: false,
  files: [{ name: `${name}.gcode`, sha256: name }],
  gcodes: 1,
  fileIds: [],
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
  - region "Collections":
    - checkbox "Select folder Parts"
    - button "Parts 1 model"
  - radio "All 1" [checked]
${card("bracket")}`;
const PARTS = `${TREE}- main:
  - heading "Parts" [level=1]
  - checkbox "Select folder Small"
  - button "Small 0 models"
  - radio "All 1" [checked]
  - article:
    - 'checkbox "Select gear: \\"big\\""'
`;
const RENAME_MODEL = `- 'button "Rename gear: \\"big\\""'`;
const DETAIL = `${TREE}- main:
  - 'heading "gear: \\"big\\"" [level=1]'
  - 'button "Remove gear: \\"big\\" from favorites"'
  ${RENAME_MODEL}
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

const GUIDE: StoredDocument = {
  id: 6,
  name: "guide",
  holds: "text",
  content: "One",
  collection: "Parts",
  model: null,
};
const documentPage = (name: string, text: string) => `${TREE}- main:
  - heading "${name}" [level=1]
  - tab "Edit"
  - tab "Preview" [selected]
  - button "Export as PDF"
  - tabpanel "Preview":
    - paragraph: ${text}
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

const mark = (sha256: string, changes: Partial<Mark> = {}): Mark => ({
  sha256,
  label: "",
  status: "",
  notes: "",
  tags: [],
  recommended: false,
  ...changes,
});
const NOTED: Stored = {
  ...stored,
  models: [
    model(5, "lid", {
      files: ["one.gcode", "two.gcode", "lid.stl"].map((name) => ({ name, sha256: name })),
      gcodes: 2,
      kept: {
        source: "https://example.com/lid",
        marks: [
          mark("one.gcode", { label: "cut 3", status: "known_good", recommended: true }),
          mark("two.gcode"),
          mark("lid.stl"),
        ],
        trashedFiles: [],
      },
    }),
  ],
  collections: [
    { id: 1, path: "Parts", address: "parts", tags: ["petg", "draft"], description: "Shelf A" },
    { id: 2, path: "Empty", address: "empty", tags: [], description: "" },
    { id: 3, path: "Rich", address: "rich", tags: [], description: "Shelf **B**" },
  ],
};
const headed = (tags: string[], told: string) => `- main:
  - heading "Parts" [level=1]
${tags.map((tag) => `  - button "Remove tag ${tag}"\n`).join("")}  - button "Add tag"
${told}  - region "Collections"
`;
const TOLD = '  - paragraph: Shelf A\n  - button "Edit"\n';
const REVISIONS = `- main:
  - tabpanel "Print":
    - list "Revisions":
      - listitem:
        - button "Rev 2 Unmarked 6.8 g · No prints · now" [pressed]
      - listitem:
        - button "Rev 1 cut 3 Known good Recommended 6.8 g · No prints · now"
`;
const SOURCE = `- main:
  - tabpanel "Overview":
    - region "Source and license":
      - term: Source
      - definition:
        - link "Source model Opens in a new tab":
          - /url: https://example.com/lid
`;

describe("what a user noted", () => {
  const wrong = (address: string, snapshot: string) => {
    const { facts, ...shown } = factsOf(address, snapshot);
    const kept = new Set([
      "collection tags",
      "collection description",
      "revision states",
      "source",
    ]);
    const noted = { ...shown, absent: [], facts: facts.filter(({ name }) => kept.has(name)) };
    expect(noted.facts).not.toEqual([]);
    return compareShown(noted, NOTED).map(({ subject }) => subject.split(" at ")[0]);
  };
  it.each([
    { what: "a collection", at: "/?c=parts", snapshot: headed(["petg", "draft"], TOLD) },
    {
      what: "a collection without notes",
      at: "/?c=empty",
      snapshot: headed([], '  - button "Add a description"\n'),
    },
    { what: "a formatted description", at: "/?c=rich", snapshot: headed([], TOLD) },
    { what: "the Revisions of a Model", at: "/models/5", snapshot: REVISIONS },
    { what: "the source of a Model", at: "/models/5", snapshot: SOURCE },
  ])("is right for $what", ({ at, snapshot }) => {
    expect(wrong(at, snapshot)).toEqual([]);
  });
  it.each([
    { fact: "collection tags", at: "/?c=parts", snapshot: headed(["petg"], TOLD) },
    { fact: "collection tags", at: "/?c=empty", snapshot: headed(["petg"], "") },
    {
      fact: "collection description",
      at: "/?c=parts",
      snapshot: headed(["petg", "draft"], '  - button "Add a description"\n'),
    },
    {
      fact: "collection description",
      at: "/?c=parts",
      snapshot: headed(["petg", "draft"], TOLD.replace("Shelf A", "Shelf")),
    },
    {
      fact: "revision states",
      at: "/models/5",
      snapshot: REVISIONS.replace("good Recommended", "good"),
    },
    {
      fact: "revision states",
      at: "/models/5",
      snapshot: REVISIONS.replace("Known good", "Failed"),
    },
    { fact: "revision states", at: "/models/5", snapshot: REVISIONS.replace("cut 3 ", "") },
    { fact: "source", at: "/models/5", snapshot: SOURCE.replace('link "Source', 'button "Add') },
  ])("is wrong in the $fact of $at", ({ fact, at, snapshot }) => {
    expect(wrong(at, snapshot)).toEqual([fact]);
  });
});

describe("rights", () => {
  const seenBy = (role: Role, address: string, snapshot: string) => {
    const [first, second] = stored.models;
    const seen: Stored = {
      ...stored,
      models: [first, { ...second, role }],
      collections: stored.collections.map((one) => ({ ...one, role })),
      documents: [{ ...GUIDE, role }],
      seenBy: "robin",
    };
    return compareShown(factsOf(address, snapshot), seen)
      .map(({ subject }) => subject.split(" at ")[0])
      .filter((fact) => fact === "rights");
  };
  const NO_CREATION = 'button "New collection" [disabled]';
  const OPEN = PARTS.replace(
    '  - radio "All 1"',
    '  - button "Add tag"\n  - button "New collection"\n  - radio "All 1"',
  );
  const EDITS = OPEN.replace('button "New collection"', NO_CREATION);
  const LOOKS = EDITS.replace('  - button "Add tag"\n', "");
  const TEXT = documentPage("guide", "One");

  it.each<{ page: string; address: string; views: Partial<Record<Role, string>> }>([
    {
      page: "a collection",
      address: COLLECTION,
      views: { admin: OPEN, edit: EDITS, view: LOOKS },
    },
    {
      page: "a Model",
      address: "/models/2",
      views: { edit: DETAIL, view: DETAIL.replace(`  ${RENAME_MODEL}\n`, "") },
    },
    {
      page: "a document",
      address: "/documents/6",
      views: { edit: TEXT, view: TEXT.replace('  - tab "Edit"\n', "") },
    },
  ])("on $page are what the person may do", ({ address, views }) => {
    const pairs = Object.entries(views);
    const roles = (["admin", "edit", "view"] as const).filter((role) => views[role]);
    for (const role of roles)
      for (const [shown, snapshot] of pairs)
        expect(seenBy(role, address, snapshot), `${shown} to ${role}`).toEqual(
          shown === role ? [] : ["rights"],
        );
  });
});

describe("documents", () => {
  const holding = (changes: Partial<StoredDocument> = {}): Stored => ({
    ...stored,
    documents: [
      { ...GUIDE, ...changes },
      { ...GUIDE, id: 7, name: "manual", model: 2 },
    ],
  });
  const wrong = (address: string, snapshot: string, kept = holding()) =>
    compareShown(factsOf(address, snapshot), kept).map(({ subject }) => subject.split(" at ")[0]);
  const listed = (name: string) => `${TREE}- main:
  - heading "Parts" [level=1]
  - button "New collection"
  - region "Documents":
    - heading "Documents" [level=2]
    - link "${name} markdown · now":
      - /url: /documents/6
    - link "Open"
    - button "Delete document"
`;
  const attached = (name: string) => `${TREE}- main:
  - 'heading "gear: \\"big\\"" [level=1]'
  - 'button "Remove gear: \\"big\\" from favorites"'
  ${RENAME_MODEL}
  - tab "Documentation" [selected]
  - tab "Print 2"
  - region "Attachments · 1":
    - link "${name} sheet.xlsx · now":
      - /url: /documents/7
`;
  const IN_PARTS = `${COLLECTION}&v=docs`;

  it.each([
    { what: "the documents of a collection", address: IN_PARTS, snapshot: listed("guide") },
    { what: "the documents of a Model", address: "/models/2", snapshot: attached("manual") },
    { what: "a document", address: "/documents/6", snapshot: documentPage("guide", "One") },
  ])("are right for $what", ({ address, snapshot }) => {
    expect(wrong(address, snapshot)).toEqual([]);
  });
  it.each([
    { fact: "documents", address: IN_PARTS, snapshot: listed("notes") },
    { fact: "attachments", address: "/models/2", snapshot: attached("guide") },
    { fact: "document name", address: "/documents/6", snapshot: documentPage("notes", "One") },
    { fact: "document text", address: "/documents/6", snapshot: documentPage("guide", "Two") },
  ])("are wrong in the $fact", ({ fact, address, snapshot }) => {
    expect(wrong(address, snapshot)).toEqual([fact]);
  });
  describe("of a Model whose page has no section for them", () => {
    const [bare] = attached("manual").split('  - region "Attachments');
    const page = (snapshot: string, kept?: Stored) =>
      compareShown(factsOf("/models/2", snapshot), kept ?? holding()).map(
        ({ kind, expected }) => `${kind} ${expected}`,
      );
    it("are missed when it has some", () => {
      expect(page(bare)).toEqual(["page-incomplete attachments, or an alert"]);
    });
    it("are not missed when it has none", () => {
      expect(page(bare, { ...stored, documents: [GUIDE] })).toEqual([]);
    });
    it("are not missed on another tab", () => {
      const overview = bare.replace('"Documentation" [selected]', '"Documentation"');
      expect(factsOf("/models/2", overview).absent).not.toContain("attachments");
    });
  });
  it("are not on the page of one that was deleted", () => {
    const shown = wrong("/documents/9", documentPage("guide", "One"));
    expect(shown).toContain("document name");
  });
  it("are not judged by a text with formatting", () => {
    const formatted = holding({ content: "# One" });
    expect(wrong("/documents/6", documentPage("guide", "One"), formatted)).toEqual([]);
  });
  it("tell nothing while one is edited", () => {
    const editor = `${TREE}- main:\n  - textbox "Document name": other\n`;
    expect(factsOf("/documents/6", editor)).toMatchObject({ absent: [] });
    expect(wrong("/documents/6", editor)).toEqual([]);
  });
});

describe("page facts", () => {
  it.each(PAGES)("finds nothing wrong with a right view of $page", ({ address, snapshot }) => {
    expect(subjects(address, snapshot)).toEqual([]);
  });
  it.each([
    { fact: "cards", at: "/", from: "Select bracket", to: "Select bolt" },
    { fact: "total", at: "/", from: "All 1", to: "All 2" },
    { fact: "folders", at: "/", from: "Select folder Parts", to: "Select folder Old" },
    { fact: "folder counts", at: "/", from: "Parts 1 model", to: "Parts 2 models" },
    { fact: "folder counts", at: COLLECTION, from: "Small 0 models", to: "Small 1 model" },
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
  it.each([
    { shown: "Parts / Small", wrong: [] },
    { shown: "Small", wrong: ["collection"] },
    { shown: "Old / Small", wrong: ["collection"] },
  ])(
    "finds $wrong wrong when a Model in Parts/Small is said to be in $shown",
    ({ shown, wrong }) => {
      const [outside, inside] = stored.models;
      const models = [outside, { ...inside, collection: "Parts/Small" }];
      const page = factsOf("/models/2", DETAIL.replace('link "Parts"', `link "${shown}"`));
      const found = compareShown(page, { ...stored, models }).map(({ subject }) => subject);
      expect(found).toEqual(wrong.map((name) => `${name} at /models/2`));
    },
  );
  it("reads the count of a folder with thousands of Models", () => {
    const { facts } = factsOf("/", ROOT.replace("Parts 1 model", "Parts 1,234 models"));
    expect(facts).toContainEqual({
      name: "folder counts",
      values: ["Parts 1234"],
      complete: true,
    });
  });
  it("notices an absent card although the count is right for the store", () => {
    expect(subjects("/", ROOT.replace(card("bracket"), ""))).toEqual(["page"]);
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
    const chosen =
      '  - combobox "Subfolders":\n    - option "With subfolders" [selected]\n    - option "This folder only"\n  - radio';
    expect(subjects("/", deep.replace("  - radio", chosen))).toEqual([]);
    expect(subjects("/", ROOT.replace("  - radio", chosen))).toEqual(["cards", "total"]);
  });
  describe("incomplete pages", () => {
    const MODEL = ["name", "favorite", "revisions", "description", "collection", "tags"];
    const READERS = [
      { page: "the Library", address: "/", all: ["total", "cards"] },
      { page: "a collection", address: COLLECTION, all: ["total", "cards"] },
      { page: "a Model", address: "/models/2", all: MODEL },
      {
        page: "Trash",
        address: "/settings?section=trash",
        all: ["deleted Models", "deleted collections"],
      },
    ];
    const VIEWS = READERS.flatMap((reader) => [
      { ...reader, view: "a blank main", snapshot: `${TREE}- main` },
      { ...reader, view: "no main", snapshot: TREE },
      { ...reader, view: "nothing at all", snapshot: "" },
      { ...reader, view: "a skeleton", snapshot: `${TREE}- main:\n  - status: Loading\n` },
    ]);
    const kinds = (address: string, snapshot: string) =>
      compareShown(factsOf(address, snapshot), stored).map(({ kind }) => kind);

    it.each(VIEWS)("are reported for $view in $page", ({ address, all, snapshot }) => {
      expect(factsOf(address, snapshot).absent).toEqual(all);
      expect(kinds(address, snapshot)).toEqual(["page-incomplete"]);
    });
    it.each(VIEWS)("are accepted for $view in $page with an alert", ({ address, snapshot }) => {
      const told = `${snapshot}\n- alert: Something went wrong`;
      expect(kinds(address, told)).toEqual([]);
    });
    it("are reported beside an empty alert region", () => {
      expect(kinds("/", "- alert")).toEqual(["page-incomplete"]);
    });
    it("are reported for a Library without its count", () => {
      const waiting = ROOT.replace('radio "All 1"', 'radio "All"');
      expect(factsOf("/", waiting).absent).toEqual(["total"]);
      expect(kinds("/", waiting)).toEqual(["page-incomplete"]);
    });
    it.each([
      { fact: "name", lines: / {2}- 'heading.*\n/ },
      { fact: "favorite", lines: / {2}- 'button "Remove.*\n/ },
      { fact: "revisions", lines: / {2}- tab "Print 2"\n/ },
      { fact: "description", lines: / {4}- term: Description\n.*\n/ },
      { fact: "collection", lines: / {4}- term: Collection\n.*\n.*\n.*\n/ },
      { fact: "tags", lines: / {4}- term: Tags\n[^]*$/ },
    ])("are reported for a Model without its $fact", ({ fact, lines }) => {
      const part = DETAIL.replace(lines, "");
      expect(part).not.toBe(DETAIL);
      expect(factsOf("/models/2", part).absent).toEqual([fact]);
      expect(kinds("/models/2", part)).toEqual(["page-incomplete"]);
    });
    it("do not include a Model that no longer exists", () => {
      expect(kinds("/models/3", `${TREE}- main`)).toEqual([]);
    });
    it.each([
      { model: "a deleted Model", address: "/models/3", reported: [] },
      { model: "a stored Model", address: "/models/2", reported: ["page-incomplete"] },
    ])("are $reported when $model is said not to exist", ({ address, reported }) => {
      const missing = `${TREE}- main:\n  - heading "Model not found" [level=1]\n`;
      expect(kinds(address, missing)).toEqual(reported);
    });
    it("do not hide a deleted Model that is still drawn", () => {
      expect(subjects("/models/3", DETAIL)).toContain("name");
    });
    it("do not include the collection of a Model outside collections", () => {
      const outside = DETAIL.replace(/ {4}- term: Collection\n.*\n.*\n.*\n/, "")
        .replaceAll('gear: \\"big\\"', "bracket")
        .replace("Remove bracket from", "Add bracket to")
        .replace("Print 2", "Print 1")
        .replace('"Print: two"', '\n      - button "Add description"')
        .replace("      - text: petg\n      - text: spare\n", "");
      expect(kinds("/models/1", outside)).toEqual([]);
    });
    it("do not include the details of a Model while another tab is open", () => {
      const files = DETAIL.replace(/ {2}- region "Model details":[^]*$/, "").replace(
        'tab "Print 2"',
        'tab "Print 2" [selected]',
      );
      expect(kinds("/models/2", files)).toEqual([]);
    });
    it("do not include an empty Library or an empty Trash", () => {
      const none = { ...stored, models: [], trash: [], collections: [], trashedCollections: [] };
      const empty = '- main:\n  - radio "All 0" [checked]\n';
      const trash = '- main:\n  - region "Deleted items":\n    - strong: Trash is empty.\n';
      expect(compareShown(factsOf("/", empty), none)).toEqual([]);
      expect(compareShown(factsOf("/settings?section=trash", trash), none)).toEqual([]);
    });
    it("do not include a page the observer has no reader for", () => {
      expect(factsOf("/materials", "- main").absent).toEqual([]);
    });
    it("do not include a page behind a dialog", () => {
      expect(factsOf("/", '- dialog "New collection"').absent).toEqual([]);
    });
  });
  it("judges nothing behind an open dialog", () => {
    expect(factsOf("/", '- dialog "New collection"').facts).toEqual([]);
  });
  it("does not take a title being edited for a missing name", () => {
    const editing = DETAIL.replace(/ {2}- 'heading.*\n/, '  - textbox "Model name": gear\n');
    expect(subjects("/models/2", editing)).toEqual([]);
  });
  it.each([
    { shown: "petg spare", wrong: [] },
    { shown: "spare petg", wrong: [] },
    { shown: "petg", wrong: ["tags"] },
    { shown: "petg spare old", wrong: ["tags"] },
  ])("reads the tags of a Model from one line, $shown", ({ shown, wrong }) => {
    const line = DETAIL.replace("- text: petg\n      - text: spare", `- text: ${shown}`);
    expect(line).not.toBe(DETAIL);
    expect(subjects("/models/2", line)).toEqual(wrong);
  });
  it.each([
    { shown: "with the saved tags", kept: "$&", wrong: [] },
    { shown: "without a saved tag", kept: "\n      - text: petg", wrong: ["tags"] },
  ])("does not take what a page says of an unsaved tag for a tag, $shown", ({ kept, wrong }) => {
    const told =
      '\n      - alert:\n        - paragraph: These tags couldn’t be saved.\n        - paragraph: "Add tags: old"\n        - button "Retry"';
    const page = DETAIL.replace(/\n {6}- text: petg\n {6}- text: spare/, `${kept}${told}`);
    expect(page).toContain("Add tags: old");
    expect(subjects("/models/2", page)).toEqual(wrong);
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
