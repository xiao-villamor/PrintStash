import { defineRule } from "@oxlint/plugins";

import type { ESTree, SourceCode } from "@oxlint/plugins";

import {
	effectCallback,
	enclosingFunction,
	isFunctionNode,
	resolveVariable,
} from "../shared/react.ts";
import type { FunctionNode, Identifier } from "../shared/react.ts";

type Node = ESTree.Node;

function unwrapped(node: Node): Node {
	let current = node;
	while (
		current.type === "ChainExpression" ||
		current.type === "ParenthesizedExpression" ||
		current.type === "TSNonNullExpression" ||
		(current.type === "UnaryExpression" && current.operator === "void")
	) {
		current = current.type === "UnaryExpression" ? current.argument : current.expression;
	}
	return current;
}

function isParameterOf(sourceCode: SourceCode, identifier: Identifier, host: FunctionNode) {
	const variable = resolveVariable(sourceCode, identifier);
	return variable?.defs.some(
		(definition) => definition.type === "Parameter" && definition.node === host,
	);
}

function receivedCallback(sourceCode: SourceCode, node: Node, host: FunctionNode): string | null {
	const call = unwrapped(node);
	if (call.type !== "CallExpression" || call.arguments.length === 0) return null;
	const callee = unwrapped(call.callee);
	if (callee.type === "Identifier") {
		return isParameterOf(sourceCode, callee, host) ? callee.name : null;
	}
	if (
		callee.type !== "MemberExpression" ||
		callee.computed ||
		callee.property.type !== "Identifier" ||
		callee.object.type !== "Identifier" ||
		!/^on[A-Z]/.test(callee.property.name)
	) {
		return null;
	}
	return isParameterOf(sourceCode, callee.object, host) ? callee.property.name : null;
}

function isBareReturn(statement: ESTree.Statement): boolean {
	if (statement.type === "BlockStatement") {
		return statement.body.length === 1 && isBareReturn(statement.body[0]);
	}
	return statement.type === "ReturnStatement" && statement.argument === null;
}

function notices(
	sourceCode: SourceCode,
	statement: ESTree.Statement,
	host: FunctionNode,
): string[] | null {
	if (isBareReturn(statement)) return [];
	if (statement.type === "ExpressionStatement") {
		const name = receivedCallback(sourceCode, statement.expression, host);
		return name === null ? null : [name];
	}
	if (statement.type === "BlockStatement") {
		const found: string[] = [];
		for (const inner of statement.body) {
			const names = notices(sourceCode, inner, host);
			if (names === null) return null;
			found.push(...names);
		}
		return found;
	}
	if (statement.type === "IfStatement") {
		const consequent = notices(sourceCode, statement.consequent, host);
		const alternate =
			statement.alternate === null ? [] : notices(sourceCode, statement.alternate, host);
		return consequent === null || alternate === null ? null : [...consequent, ...alternate];
	}
	return null;
}

/** Reject effects that only tell the parent a value it could have owned. */
export const noEffectParentNoticeRule = defineRule({
	meta: {
		type: "problem",
		docs: {
			description: "Disallow effects that only pass a value to a callback the component received.",
		},
		messages: {
			parentNotice:
				"This effect only passes a value to `{{callback}}`, so the parent paints once with the old one. Keep the value in the parent, or in a hook that both read, and call `{{callback}}` from the event that changes it. Keep effects for external systems.",
		},
	},
	createOnce(context) {
		return {
			CallExpression(node) {
				const callback = effectCallback(context.sourceCode, node);
				const host = enclosingFunction(node);
				if (callback === null || callback.body === null || host === null) return;
				const { body } = callback;
				const names = isFunctionNode(body)
					? null
					: body.type === "BlockStatement"
						? notices(context.sourceCode, body, host)
						: [receivedCallback(context.sourceCode, body, host)].filter((name) => name !== null);
				if (names === null || names.length === 0) return;
				context.report({ node, messageId: "parentNotice", data: { callback: names[0] } });
			},
		};
	},
});
