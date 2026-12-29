import { defineRule } from "@oxlint/plugins";

import type { ESTree } from "@oxlint/plugins";

import { enclosingFunction, reactExportName, resolveVariable } from "../shared/react.ts";

const EFFECT_HOOKS = new Set(["useEffect", "useLayoutEffect"]);
const LISTENER = "onAuthChange";

/** Reject hand-written copies of the session subscription that two shared hooks own. */
export const noEffectSessionListenerRule = defineRule({
	meta: {
		type: "problem",
		docs: {
			description: "Disallow subscribing to session changes from an effect.",
		},
		messages: {
			sessionListener:
				"Use `useSessionChange(forget)` to clear what a view holds for the account that left, or `useCommandLifecycle()` when the view also waits for a command. They release the listener and abort the command.",
		},
	},
	createOnce(context) {
		return {
			CallExpression(node) {
				if (node.callee.type !== "Identifier") return;
				const [definition] = resolveVariable(context.sourceCode, node.callee)?.defs ?? [];
				if (definition?.type !== "ImportBinding") return;
				const specifier = definition.node;
				if (specifier.type !== "ImportSpecifier") return;
				const { imported } = specifier;
				if ((imported.type === "Identifier" ? imported.name : imported.value) !== LISTENER) return;
				let owner = enclosingFunction(node);
				while (owner !== null) {
					const parent: ESTree.Node | null = owner.parent;
					if (
						parent?.type === "CallExpression" &&
						parent.arguments[0] === owner &&
						parent.callee.type !== "Super" &&
						parent.callee.type !== "V8IntrinsicExpression" &&
						EFFECT_HOOKS.has(reactExportName(context.sourceCode, parent.callee) ?? "")
					) {
						context.report({ node, messageId: "sessionListener" });
						return;
					}
					owner = enclosingFunction(owner);
				}
			},
		};
	},
});
