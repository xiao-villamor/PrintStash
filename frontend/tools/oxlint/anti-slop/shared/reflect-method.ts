import type { ESTree, SourceCode } from "@oxlint/plugins";

import { constBinding, resolveVariable } from "./const-binding.ts";

function isGlobalReflect(sourceCode: SourceCode, expression: ESTree.Expression): boolean {
  if (expression.type !== "Identifier" || expression.name !== "Reflect") return false;
  if (sourceCode.isGlobalReference(expression)) return true;
  const variable = resolveVariable(sourceCode, expression);
  return variable === null || variable.defs.length === 0;
}

/** Reports whether a call target names one method on the global Reflect object. */
export function isGlobalReflectMethodCall(
  sourceCode: SourceCode,
  callee: ESTree.Expression,
  methodName: string,
): boolean {
  if (!("property" in callee) || !("object" in callee) || !("computed" in callee)) return false;
  if (callee.object.type !== "Identifier") return false;
  const property = callee.property;
  const matches = callee.computed
    ? property.type === "Literal" && property.value === methodName
    : property.type === "Identifier" && property.name === methodName;
  if (!matches) return false;
  if (isGlobalReflect(sourceCode, callee.object)) return true;
  const binding = constBinding(sourceCode, callee.object);
  return binding !== null && isGlobalReflect(sourceCode, binding.init);
}
