import { defineRule } from "@oxlint/plugins";
import type { ESTree, SourceCode } from "@oxlint/plugins";

import { constBinding } from "../shared/const-binding.ts";

function unwrapParentheses(node: ESTree.Expression): ESTree.Expression {
  let current = node;
  while (current.type === "ParenthesizedExpression") {
    current = current.expression;
  }
  return current;
}

function isEmptyObjectExpression(node: ESTree.Expression): boolean {
  return node.type === "ObjectExpression" && node.properties.length === 0;
}

function isEmptyBranch(sourceCode: SourceCode, branch: ESTree.Expression): boolean {
  const expression = unwrapParentheses(branch);
  if (expression.type !== "Identifier") return isEmptyObjectExpression(expression);
  const binding = constBinding(sourceCode, expression);
  if (!binding || !isEmptyObjectExpression(binding.init)) return false;
  const uses = binding.references.filter((reference) => !reference.init);
  return (
    uses.length === 1 &&
    uses[0].identifier === expression &&
    binding.declaration.parent.type !== "ExportNamedDeclaration" &&
    !sourceCode.getScope(binding.declaration).through.some(
      ({ identifier }) =>
        identifier.name === "eval" &&
        identifier.parent.type === "CallExpression" &&
        identifier.parent.callee === identifier,
    )
  );
}

function isConditionalEmptyObjectSpread(sourceCode: SourceCode, node: ESTree.Expression): boolean {
  const conditional = unwrapParentheses(node);
  return (
    conditional.type === "ConditionalExpression" &&
    (isEmptyBranch(sourceCode, conditional.consequent) ||
      isEmptyBranch(sourceCode, conditional.alternate))
  );
}

/** Ban conditional empty-object spreads without changing their omission semantics. */
export const noConditionalEmptyObjectSpreadRule = defineRule({
  meta: {
    type: "suggestion",
    docs: {
      description:
        "Disallow object spreads that conditionally spread an empty object to omit fields.",
    },
    messages: {
      avoid:
        "This conditional spread hides property omission behind an empty object. Build the object in separate statements and add the property only when present.",
    },
  },
  createOnce(context) {
    return {
      SpreadElement(node) {
        if (node.parent.type !== "ObjectExpression") return;

        if (isConditionalEmptyObjectSpread(context.sourceCode, node.argument)) {
          context.report({ node, messageId: "avoid" });
        }
      },
    };
  },
});
