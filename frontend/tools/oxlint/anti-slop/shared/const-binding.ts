import type { ESTree, Scope, SourceCode, Variable } from "@oxlint/plugins";

export function resolveVariable(
  sourceCode: SourceCode,
  identifier: ESTree.IdentifierReference,
): Variable | null {
  let scope: Scope | null = sourceCode.getScope(identifier);
  while (scope !== null) {
    const variable = scope.set.get(identifier.name);
    if (variable !== undefined) return variable;
    scope = scope.upper;
  }
  return null;
}

export function constBinding(sourceCode: SourceCode, identifier: ESTree.IdentifierReference) {
  const variable = resolveVariable(sourceCode, identifier);
  if (!variable || variable.defs.length !== 1) return null;
  const [definition] = variable.defs;
  const declarator = definition.node;
  if (
    definition.type !== "Variable" ||
    declarator.type !== "VariableDeclarator" ||
    declarator.id.type !== "Identifier" ||
    declarator.parent.type !== "VariableDeclaration" ||
    declarator.parent.kind !== "const" ||
    declarator.init === null ||
    variable.references.some((reference) => !reference.init && reference.isWrite())
  ) {
    return null;
  }
  return { declaration: declarator.parent, init: declarator.init, references: variable.references };
}
