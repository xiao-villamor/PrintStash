import { posix } from "node:path";
import { parseSync, Visitor, type Argument, type Program, type Statement } from "oxc-parser";

const TRANSPORT = "lib/api/request.ts";
const API = /^lib\/api\/(.*)\.tsx?$/;
const SENDERS = new Set(["sendJson", "sendForm", "sendFormWithProgress", "sendAction"]);
const REQUESTS = new Set(["requestApi", "requestPublicApi", "requestVisitorApi", "fetch"]);
const SAFE = new Set(["GET", "HEAD"]);

/** The sources of the web application, by their paths in `src`. */
export type Sources = ReadonlyMap<string, string>;

/**
 * What sends a change to a server. `api` are the functions that `src/lib/api` offers, by their
 * module, also if another function sends the change for them. `apart` are those of any other file,
 * by its path. A class stands for its methods. `src/lib/api/request.ts` sends what it is given, so
 * it is in neither.
 */
export type Writes = { api: Map<string, string[]>; apart: Map<string, string[]> };

type Origin = { path: string; name: string };
type Span = { start: number; end: number };
type Piece = { sends: boolean; uses: Set<string> };
type Module = { pieces: Map<string, Piece>; imports: Map<string, Origin>; offered: Set<string> };

function mayChange(options: Argument | undefined): boolean {
  if (!options) return false;
  if (options.type !== "ObjectExpression") return true;
  let isSafe = true;
  for (const property of options.properties) {
    if (property.type === "SpreadElement") isSafe = false;
    else if (property.key.type === "Identifier" && property.key.name === "method")
      isSafe = property.value.type === "Literal" && SAFE.has(String(property.value.value));
  }
  return !isSafe;
}

function declaredBy(node: Statement): [string, Span][] {
  const isDefault = node.type === "ExportDefaultDeclaration";
  const own = isDefault || node.type === "ExportNamedDeclaration" ? node.declaration : node;
  if (own?.type === "VariableDeclaration")
    return own.declarations.flatMap((one): [string, Span][] =>
      one.id.type === "Identifier" ? [[one.id.name, one]] : [],
    );
  if (own?.type === "FunctionDeclaration" || own?.type === "ClassDeclaration")
    return [[isDefault ? "default" : (own.id?.name ?? ""), own]];
  return own && isDefault ? [["default", own]] : [];
}

function importsOf({ body }: Program, find: (specifier: string) => string): Map<string, Origin> {
  const imports = new Map<string, Origin>();
  for (const node of body)
    if (node.type === "ImportDeclaration")
      for (const one of node.specifiers) {
        const imported = one.type === "ImportSpecifier" ? one.imported : null;
        const name = imported?.type === "Identifier" ? imported.name : "*";
        imports.set(one.local.name, { path: find(node.source.value), name });
      }
  return imports;
}

function offeredBy(node: Statement): string[] {
  if (node.type === "ExportDefaultDeclaration") return ["default"];
  if (node.type !== "ExportNamedDeclaration" || node.source) return [];
  const listed = node.specifiers.flatMap(({ local }) =>
    local.type === "Identifier" ? [local.name] : [],
  );
  return [...declaredBy(node).map(([name]) => name), ...listed];
}

function moduleOf(path: string, source: string, sources: Sources): Module {
  const { program, errors } = parseSync(path, source);
  if (errors.length) throw new Error(`${path}: ${errors[0]?.message}`);
  const find = (specifier: string) => {
    const base = specifier.startsWith("@/")
      ? specifier.slice(2)
      : posix.join(posix.dirname(path), specifier);
    const ends = ["", ".ts", ".tsx", "/index.ts", "/index.tsx"];
    return ends.map((end) => base + end).find((one) => sources.has(one)) ?? specifier;
  };
  const imports = importsOf(program, find);
  const names: (Span & { name: string })[] = [];
  const sending: Span[] = [];
  new Visitor({
    Identifier: (node) => void names.push(node),
    NewExpression: (node) => {
      if (node.callee.type === "Identifier" && node.callee.name === "XMLHttpRequest")
        sending.push(node);
    },
    CallExpression: (node) => {
      const { callee, arguments: given } = node;
      const property = callee.type === "MemberExpression" ? callee.property : callee;
      if (property.type !== "Identifier") return;
      const origin = callee.type === "Identifier" ? imports.get(callee.name)?.name : null;
      const name = origin ?? property.name;
      if (name === "sendBeacon" || SENDERS.has(name)) sending.push(node);
      if (REQUESTS.has(name) && mayChange(given[1])) sending.push(node);
    },
  }).visit(program);
  const pieceAt = ({ start, end }: Span): Piece => {
    const isInside = (one: Span) => one.start >= start && one.end <= end;
    return {
      sends: sending.some(isInside),
      uses: new Set(names.filter(isInside).map(({ name }) => name)),
    };
  };
  return {
    imports,
    offered: new Set(program.body.flatMap(offeredBy)),
    pieces: new Map(program.body.flatMap(declaredBy).map(([name, span]) => [name, pieceAt(span)])),
  };
}

/** Find what sends a change, by its syntax. A call that is given its method counts as one. */
export function writesOf(sources: Sources): Writes {
  const modules = new Map<string, Module>();
  for (const [path, source] of sources)
    if (path !== TRANSPORT) modules.set(path, moduleOf(path, source, sources));
  const isSending = ({ path, name }: Origin, asked: ReadonlySet<string>): boolean => {
    const own = modules.get(path);
    const key = `${path}: ${name}`;
    if (!own || asked.has(key)) return false;
    const known = new Set([...asked, key]);
    const { sends, uses } = own.pieces.get(name) ?? { sends: false, uses: new Set([name]) };
    return (
      sends ||
      [...uses].some((used) => {
        const origin = own.imports.get(used) ?? { path, name: used };
        return isSending(origin, known);
      })
    );
  };
  const api = new Map<string, string[]>();
  const apart = new Map<string, string[]>();
  for (const [path, { offered, pieces }] of modules) {
    const [, module] = API.exec(path) ?? [];
    const found = module
      ? [...offered].filter((name) => isSending({ path, name }, new Set()))
      : [...pieces].filter(([, { sends }]) => sends).map(([name]) => name);
    if (found.length) (module ? api : apart).set(module ?? path, found);
  }
  return { api, apart };
}
