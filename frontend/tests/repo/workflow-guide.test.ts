/**
 * An agent follows the guide of `verify-workflow` word by word, so a name that no longer
 * exists stops it. Every command, path, symbol, evidence key and label in the guide must be
 * found where the guide says it is.
 *
 * In the guide, code in the text of a link is a symbol of the linked file. Other code is a
 * command, or appears in the workflow, the harness or a file that the page links to. In a
 * reference, bold is a label of the application.
 */
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { basename, dirname, join, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import english from "../../src/locales/en.json";

const FRONTEND = resolve(__dirname, "../..");
const ROOT = resolve(FRONTEND, "..");
const SKILL = join(ROOT, ".agents/skills/verify-workflow");
const REFERENCES = join(SKILL, "references");
const WORKFLOWS = join(FRONTEND, "tests/e2e-real/workflows");
const HARNESS = join(FRONTEND, "tests/e2e-real/harness");

const read = (path: string) => readFileSync(path, "utf8");
const names = (directory: string, suffix: string) =>
  readdirSync(directory)
    .filter((name) => name.endsWith(suffix))
    .map((name) => name.slice(0, -suffix.length))
    .sort();
const references = names(REFERENCES, ".md");
const workflows = names(WORKFLOWS, ".spec.ts");
const scripts: Record<string, string> = JSON.parse(read(join(FRONTEND, "package.json"))).scripts;
const labels = new Set(Object.values(english));

const LINK = /\[((?:[^\]`]|`[^`]*`)+)\]\(([^)\s]+)\)/g;
const CODE = /`([^`]+)`/g;
const FENCE = /^ *```bash\n([\s\S]*?)^ *```$/gm;
const PLACEHOLDER = "<workflow>";

const slug = (heading: string) =>
  heading
    .toLowerCase()
    .replaceAll(/[^\w\- ]/g, "")
    .replaceAll(" ", "-");
const headings = (markdown: string) =>
  [...markdown.matchAll(/^#+ (.+)$/gm)].map(([, heading]) => slug(heading));
const holds = (source: string, symbol: string) =>
  new RegExp(`(?<![\\w])${RegExp.escape(symbol)}(?![\\w])`).test(source);

function linkProblems(page: string, markdown: string): string[] {
  return [...markdown.matchAll(LINK)].flatMap(([, text, target]) => {
    const [path, anchor] = target.split("#");
    const file = resolve(dirname(page), path);
    if (!existsSync(file)) return [`no file ${target}`];
    const source = read(file);
    if (anchor && !headings(source).includes(anchor)) return [`no heading ${target}`];
    return [...text.matchAll(CODE)].flatMap(([, symbol]) =>
      holds(source, symbol) ? [] : [`no ${symbol} in ${target}`],
    );
  });
}

function harnessProblems([command, , workflow]: string[]): string[] {
  if (!read(join(HARNESS, "cli.ts")).includes(`command === "${command}"`))
    return [`no harness command ${command}`];
  const known = command !== "act" || [PLACEHOLDER, ...workflows].includes(workflow);
  return known ? [] : [`no workflow ${workflow}`];
}

function testProblems(words: string[]): string[] {
  const chosen = words.indexOf("-k");
  const files = words.filter((word) => word.startsWith("tests/"));
  if (!files.length) return ["a test command without a path"];
  return files.flatMap((word) => {
    const [path, ...groups] = word.split("::");
    const file = join(ROOT, "backend", path);
    if (!existsSync(file)) return [`no test file ${path}`];
    return [...groups, ...(chosen < 0 ? [] : [words[chosen + 1]])].flatMap((name) =>
      new RegExp(`(?:class|def) ${name}\\b`).test(read(file)) ? [] : [`no test ${name} in ${path}`],
    );
  });
}

function commandProblems(line: string): string[] | null {
  const [program, ...words] = line.trim().split(/\s+/);
  if (line.startsWith("cd backend && ./scripts/test.sh ")) return testProblems(words);
  if (program !== "pnpm") return null;
  const [script, ...rest] = words;
  if (script === "harness") return harnessProblems(rest);
  if (script === "exec")
    return existsSync(join(FRONTEND, "node_modules/.bin", rest[0])) ? [] : [`no ${rest[0]}`];
  return scripts[script] ? [] : [`no script ${script}`];
}

function vocabulary(page: string, markdown: string): string {
  const linked = [...markdown.matchAll(LINK)]
    .map(([, , target]) => resolve(dirname(page), target.split("#")[0]))
    .filter((file) => existsSync(file));
  const own = [WORKFLOWS, HARNESS].flatMap((directory) =>
    readdirSync(directory).map((name) => join(directory, name)),
  );
  const spec = `${basename(page, ".md")}.spec.ts`;
  return [...linked, ...own.filter((file) => !file.endsWith(".spec.ts") || file.endsWith(spec))]
    .map(read)
    .join("\n");
}

function problemsOf(page: string, markdown: string): string[] {
  const commands = [...markdown.matchAll(FENCE)].flatMap(([, body]) => body.trim().split("\n"));
  const fenced = commands.flatMap(
    (line) => commandProblems(line.trim()) ?? [`not a command that this test knows: ${line}`],
  );
  const prose = markdown.replaceAll(FENCE, "").replaceAll(LINK, "");
  const known = vocabulary(page, markdown);
  const steps = known.match(/workflow\.(?:step|signIn)\(/g)?.length ?? 0;
  const named = [...prose.matchAll(CODE)].flatMap(([, code]) => {
    if (code === PLACEHOLDER || code === "pnpm") return [];
    if (/^\d\d$/.test(code)) return Number(code) <= steps ? [] : [`no screenshot ${code}`];
    const problems = commandProblems(code);
    return problems ?? (known.includes(code.replace(/^\.\.\/|….*$/g, "")) ? [] : [`no ${code}`]);
  });
  const bold = dirname(page) === REFERENCES ? [...prose.matchAll(/\*\*([^*]+)\*\*/g)] : [];
  const unlabelled = bold.flatMap(([, label]) =>
    labels.has(label) ? [] : [`no label ${label} in the application`],
  );
  return [...linkProblems(page, markdown), ...fenced, ...named, ...unlabelled];
}

describe("verify-workflow guide", () => {
  it("has one reference for each workflow", () => {
    expect(references).toEqual(workflows);
  });

  it("names nothing in the skill that no longer exists", () => {
    const page = join(SKILL, "SKILL.md");
    expect(problemsOf(page, read(page))).toEqual([]);
  });

  it.each(references)("names nothing in %s that no longer exists", (name) => {
    const page = join(REFERENCES, `${name}.md`);
    expect(problemsOf(page, read(page))).toEqual([]);
  });

  it.each([
    ["a file that was moved", "[code](../../../../frontend/src/gone.ts)", "no file"],
    ["a heading that was renamed", "[map](../../../../APP-MAP.md#gone)", "no heading"],
    [
      "a symbol that was renamed",
      "[`goneSymbol`](../../../../frontend/src/lib/api/fleet.ts)",
      "no goneSymbol",
    ],
    ["a script that was removed", "`pnpm gone`", "no script gone"],
    ["a harness command that was removed", "`pnpm harness gone x`", "no harness command gone"],
    [
      "a workflow that was removed",
      "```bash\npnpm harness act home gone out\n```",
      "no workflow gone",
    ],
    [
      "a test file that was moved",
      "`cd backend && ./scripts/test.sh fast tests/gone.py`",
      "no test file",
    ],
    [
      "a test that was renamed",
      "`cd backend && ./scripts/test.sh fast tests/e2e/test_backup.py::TestGone`",
      "no test TestGone",
    ],
    ["an evidence key that was renamed", "`gone after the move`", "no gone after the move"],
    ["a screenshot of a removed step", "`42`", "no screenshot 42"],
    ["a label that was reworded", "**Gone label**", "no label Gone label"],
  ])("reports %s", (_change, markdown, problem) => {
    const page = join(REFERENCES, "organise.md");
    expect(problemsOf(page, `${markdown}\n`)).toEqual([expect.stringContaining(problem)]);
  });
});
