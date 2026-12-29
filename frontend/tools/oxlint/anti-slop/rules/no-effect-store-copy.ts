import { defineRule } from "@oxlint/plugins";

import type { ESTree, SourceCode } from "@oxlint/plugins";

import {
	effectCallback,
	enclosingFunction,
	isFunctionNode,
	localStateSetter,
	resolveVariable,
} from "../shared/react.ts";
import type { FunctionNode } from "../shared/react.ts";

type Node = ESTree.Node;

const SUBSCRIBE = /^(?:subscribe|on[A-Z]\w*Change$)/;

function subscriptionName(node: ESTree.CallExpression): string | null {
	const { callee } = node;
	const name =
		callee.type === "Identifier"
			? callee.name
			: callee.type === "MemberExpression" &&
				  !callee.computed &&
				  callee.property.type === "Identifier"
				? callee.property.name
				: null;
	return name !== null && SUBSCRIBE.test(name) ? name : null;
}

function listenerOf(sourceCode: SourceCode, argument: Node): FunctionNode | null {
	if (isFunctionNode(argument)) return argument;
	if (argument.type !== "Identifier") return null;
	const variable = resolveVariable(sourceCode, argument);
	if (variable === null || variable.defs.length !== 1) return null;
	const { node } = variable.defs[0];
	if (node.type === "VariableDeclarator") {
		return node.init !== null && isFunctionNode(node.init) ? node.init : null;
	}
	return isFunctionNode(node) && node.type === "FunctionDeclaration" ? node : null;
}

function onlyExpression(listener: FunctionNode): Node | null {
	const { body } = listener;
	if (body === null) return null;
	if (body.type !== "BlockStatement") return body;
	if (body.body.length !== 1) return null;
	const [statement] = body.body;
	return statement.type === "ExpressionStatement" ? statement.expression : null;
}

function readsImportedStore(sourceCode: SourceCode, node: Node): boolean {
	if (node.type === "ChainExpression") return readsImportedStore(sourceCode, node.expression);
	if (node.type === "MemberExpression") return readsImportedStore(sourceCode, node.object);
	if (node.type !== "CallExpression") return false;
	if (node.callee.type !== "Identifier") return readsImportedStore(sourceCode, node.callee);
	const variable = resolveVariable(sourceCode, node.callee);
	return variable?.defs.some((definition) => definition.type === "ImportBinding") ?? false;
}

/** Reject subscriptions that copy an external store into `useState`. */
export const noEffectStoreCopyRule = defineRule({
	meta: {
		type: "problem",
		docs: {
			description: "Disallow effects that copy an external store into local state.",
		},
		messages: {
			storeCopy:
				"`{{subscribe}}` copies a store into `{{setter}}` state, which misses a change made between the first paint and the effect. Read it with `useSyncExternalStore({{subscribe}}, read)`, where `read` returns the same reference until the store changes.",
		},
	},
	createOnce(context) {
		return {
			CallExpression(node) {
				const { sourceCode } = context;
				const subscribe = subscriptionName(node);
				const [argument] = node.arguments;
				if (subscribe === null || argument === undefined) return;
				let effect: Node | null = node.parent;
				while (
					effect !== null &&
					!(effect.type === "CallExpression" && effectCallback(sourceCode, effect) !== null)
				) {
					effect = effect.parent;
				}
				const host = effect === null ? null : enclosingFunction(effect);
				const listener = listenerOf(sourceCode, argument);
				if (host === null || listener === null) return;
				const write = onlyExpression(listener);
				if (write?.type !== "CallExpression" || write.arguments.length !== 1) return;
				if (write.callee.type === "Super" || write.callee.type === "V8IntrinsicExpression") return;
				const setter = localStateSetter(sourceCode, write.callee, host);
				if (setter === null || !readsImportedStore(sourceCode, write.arguments[0])) return;
				context.report({
					node,
					messageId: "storeCopy",
					data: { subscribe, setter: setter.variable.name },
				});
			},
		};
	},
});
