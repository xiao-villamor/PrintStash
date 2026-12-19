import { defineRule } from "@oxlint/plugins";

import type { ESTree, Reference, Scope, SourceCode, Variable } from "@oxlint/plugins";

type Node = ESTree.Node;

// A React `useEffect` that only copies render inputs into local `useState`
// renders twice and can overwrite a later choice. The rule has two tiers:
//
// - Exact copy (always reported): the callback makes one unconditional call to
//   a `useState` setter of the same component, which nothing else calls or
//   receives, with one plain value whose every read is covered by the
//   dependency list and is not that state itself. The state is then always its
//   initial value or that value one render late, so prefer calculating it during
//   render when inputs are immutable.
// - Review candidate (only with `review: true`): plain guards, several setters,
//   setters also written elsewhere, and snapshots whose dependencies do not
//   cover what they read. These include session transitions such as
//   resetting a draft when a dialog opens, which need an owner decision.
//
// Both tiers exclude anything that may touch an external system, defer work,
// clean up, read a ref or a global, call a function, or hand the setter to
// another owner. `useLayoutEffect` is deliberately not matched: pre-paint
// measurement is reviewed separately. Oxlint's React Compiler diagnostic
// `react(set-state-in-effect)` covers compiled components more broadly, but the
// compiler skips a whole component that carries a hook-rule suppression; this
// rule keeps the exact tier enforced there.

const REACT_MODULE = "react";
const GLOBAL_CONSTANTS = new Set(["undefined", "NaN", "Infinity"]);
const DEPENDENCY_HOOKS = new Set(["useCallback", "useEffect", "useLayoutEffect", "useMemo"]);

type FunctionNode = ESTree.ArrowFunctionExpression | ESTree.Function;
type Identifier = Extract<Node, { type: "Identifier" }>;
type StateSetter = { variable: Variable; declarator: ESTree.VariableDeclarator };
type SetterCall = { setter: StateSetter; call: ESTree.CallExpression };
type EffectScan = {
	host: FunctionNode;
	calls: SetterCall[];
	reads: Identifier[];
	guarded: boolean;
};
type ReadPath = { root: Variable; segments: string[] };

function resolveVariable(sourceCode: SourceCode, identifier: Identifier): Variable | null {
	let scope: Scope | null = sourceCode.getScope(identifier);
	while (scope !== null) {
		const variable = scope.set.get(identifier.name);
		if (variable !== undefined) return variable;
		scope = scope.upper;
	}
	return null;
}

function reactImportKind(
	sourceCode: SourceCode,
	identifier: ESTree.IdentifierReference,
): { kind: "named"; name: string } | { kind: "namespace" } | null {
	const variable = resolveVariable(sourceCode, identifier);
	if (variable === null || variable.defs.length !== 1) return null;
	const [definition] = variable.defs;
	if (definition.type !== "ImportBinding") return null;
	if (definition.parent?.type !== "ImportDeclaration") return null;
	if (definition.parent.source.value !== REACT_MODULE) return null;
	const specifier = definition.node;
	if (specifier.type === "ImportSpecifier") {
		const imported = specifier.imported;
		return { kind: "named", name: imported.type === "Identifier" ? imported.name : imported.value };
	}
	if (
		specifier.type === "ImportNamespaceSpecifier" ||
		specifier.type === "ImportDefaultSpecifier"
	) {
		return { kind: "namespace" };
	}
	return null;
}

/** Names the React export a call target resolves to, through aliases and the namespace. */
function reactExportName(sourceCode: SourceCode, callee: ESTree.Expression): string | null {
	if (callee.type === "Identifier") {
		const imported = reactImportKind(sourceCode, callee);
		return imported?.kind === "named" ? imported.name : null;
	}
	if (callee.type !== "MemberExpression" || callee.object.type !== "Identifier") return null;
	if (reactImportKind(sourceCode, callee.object)?.kind !== "namespace") return null;
	const property = callee.property;
	if (!callee.computed) return property.type === "Identifier" ? property.name : null;
	return property.type === "Literal" && typeof property.value === "string" ? property.value : null;
}

function isFunctionNode(node: Node): node is FunctionNode {
	return (
		node.type === "ArrowFunctionExpression" ||
		node.type === "FunctionDeclaration" ||
		node.type === "FunctionExpression"
	);
}

function enclosingFunction(node: Node): FunctionNode | null {
	let current: Node | null = node.parent;
	while (current !== null) {
		if (isFunctionNode(current)) return current;
		current = current.parent;
	}
	return null;
}

/** Resolves a callee to the setter of a `[value, setValue] = useState(...)` declared in `host`. */
function localStateSetter(
	sourceCode: SourceCode,
	callee: ESTree.Expression,
	host: FunctionNode,
): StateSetter | null {
	if (callee.type !== "Identifier") return null;
	const variable = resolveVariable(sourceCode, callee);
	if (variable === null || variable.defs.length !== 1) return null;
	const [definition] = variable.defs;
	if (definition.type !== "Variable") return null;
	const declarator = definition.node;
	if (declarator.type !== "VariableDeclarator") return null;
	if (declarator.id.type !== "ArrayPattern" || declarator.id.elements[1] !== definition.name) {
		return null;
	}
	const init = declarator.init;
	if (init?.type !== "CallExpression" || reactExportName(sourceCode, init.callee) !== "useState") {
		return null;
	}
	return enclosingFunction(declarator) === host ? { variable, declarator } : null;
}

function isHookDependencyList(sourceCode: SourceCode, node: Node): boolean {
	const call = node.parent;
	return (
		node.type === "ArrayExpression" &&
		call?.type === "CallExpression" &&
		DEPENDENCY_HOOKS.has(reactExportName(sourceCode, call.callee) ?? "")
	);
}

function isSetterCall(reference: Reference): boolean {
	const parent = reference.identifier.parent;
	return parent.type === "CallExpression" && parent.callee === reference.identifier;
}

/**
 * A setter handed to another owner (a prop, hook, context or callback) or
 * reassigned is shared state. Calls and hook dependency lists keep it local.
 */
function isSharedSetter(sourceCode: SourceCode, setter: Variable): boolean {
	return setter.references.some(
		(reference) =>
			!reference.init &&
			!isSetterCall(reference) &&
			!isHookDependencyList(sourceCode, reference.identifier.parent),
	);
}

/**
 * Accepts expressions that compute from render inputs without effects: no
 * calls, functions, assignments, ref `.current` reads or global reads. Records
 * every binding it reads.
 */
function isPlainValue(sourceCode: SourceCode, node: Node, reads: Identifier[]): boolean {
	switch (node.type) {
		case "Literal":
			return true;
		case "Identifier": {
			// An unresolved or undeclared name is a global, whether or not an env declares it.
			const variable = resolveVariable(sourceCode, node);
			if (variable === null || variable.defs.length === 0) return GLOBAL_CONSTANTS.has(node.name);
			reads.push(node);
			return true;
		}
		case "TemplateLiteral":
			return node.expressions.every((expression) => isPlainValue(sourceCode, expression, reads));
		case "MemberExpression": {
			if (
				(!node.computed && node.property.type === "Identifier" && node.property.name === "current") ||
				(node.computed && node.property.type === "Literal" && node.property.value === "current")
			) {
				return false;
			}
			if (node.computed && !isPlainValue(sourceCode, node.property, reads)) return false;
			return isPlainValue(sourceCode, node.object, reads);
		}
		case "ChainExpression":
			return isPlainValue(sourceCode, node.expression, reads);
		case "UnaryExpression":
			return node.operator !== "delete" && isPlainValue(sourceCode, node.argument, reads);
		case "BinaryExpression":
			return (
				node.left.type !== "PrivateIdentifier" &&
				isPlainValue(sourceCode, node.left, reads) &&
				isPlainValue(sourceCode, node.right, reads)
			);
		case "LogicalExpression":
			return (
				isPlainValue(sourceCode, node.left, reads) && isPlainValue(sourceCode, node.right, reads)
			);
		case "ConditionalExpression":
			return (
				isPlainValue(sourceCode, node.test, reads) &&
				isPlainValue(sourceCode, node.consequent, reads) &&
				isPlainValue(sourceCode, node.alternate, reads)
			);
		case "ArrayExpression":
			return node.elements.every(
				(element) => element === null || isPlainValue(sourceCode, element, reads),
			);
		case "SpreadElement":
			return isPlainValue(sourceCode, node.argument, reads);
		case "ObjectExpression":
			return node.properties.every((property) => {
				if (property.type === "SpreadElement") return isPlainValue(sourceCode, property, reads);
				if (property.kind !== "init" || property.method) return false;
				if (property.computed && !isPlainValue(sourceCode, property.key, reads)) return false;
				return isPlainValue(sourceCode, property.value, reads);
			});
		case "ParenthesizedExpression":
		case "TSAsExpression":
		case "TSSatisfiesExpression":
		case "TSNonNullExpression":
		case "TSTypeAssertion":
			return isPlainValue(sourceCode, node.expression, reads);
		default:
			return false;
	}
}

function setterCall(
	scan: EffectScan,
	sourceCode: SourceCode,
	expression: ESTree.Expression,
): boolean {
	if (expression.type !== "CallExpression") return false;
	const setter = localStateSetter(sourceCode, expression.callee, scan.host);
	if (setter === null) return false;
	if (!expression.arguments.every((value) => isPlainValue(sourceCode, value, scan.reads))) {
		return false;
	}
	scan.calls.push({ setter, call: expression });
	return true;
}

function setterStatements(
	scan: EffectScan,
	sourceCode: SourceCode,
	statement: ESTree.Statement,
): boolean {
	if (statement.type === "ExpressionStatement") {
		return setterCall(scan, sourceCode, statement.expression);
	}
	if (statement.type === "BlockStatement") {
		return statement.body.every(
			(inner) =>
				inner.type === "ExpressionStatement" && setterCall(scan, sourceCode, inner.expression),
		);
	}
	return false;
}

function bodyStatement(
	scan: EffectScan,
	sourceCode: SourceCode,
	statement: ESTree.Statement,
): boolean {
	if (statement.type !== "IfStatement") return setterStatements(scan, sourceCode, statement);
	scan.guarded = true;
	if (!isPlainValue(sourceCode, statement.test, scan.reads)) return false;
	if (!setterStatements(scan, sourceCode, statement.consequent)) return false;
	return statement.alternate === null || setterStatements(scan, sourceCode, statement.alternate);
}

/** Scans an effect callback that only copies render inputs into local state, or returns null. */
function scanDerivedState(
	sourceCode: SourceCode,
	callback: ESTree.Expression | ESTree.SpreadElement,
	host: FunctionNode,
): EffectScan | null {
	if (callback.type !== "ArrowFunctionExpression" && callback.type !== "FunctionExpression") {
		return null;
	}
	if (callback.async || callback.generator || callback.body === null) {
		return null;
	}
	const scan: EffectScan = { host, calls: [], reads: [], guarded: false };
	const body = callback.body;
	const matches =
		body.type === "BlockStatement"
			? body.body.every((statement) => bodyStatement(scan, sourceCode, statement))
			: setterCall(scan, sourceCode, body);
	// Literal-only writes (a mount flag) do not derive from render inputs.
	if (!matches || scan.calls.length === 0 || scan.reads.length === 0) return null;
	const shared = scan.calls.some(({ setter }) => isSharedSetter(sourceCode, setter.variable));
	return shared ? null : scan;
}

function unwrapExpression(node: Node): Node {
	let current = node;
	while (
		current.type === "ChainExpression" ||
		current.type === "TSNonNullExpression" ||
		current.type === "ParenthesizedExpression"
	) {
		current = current.expression;
	}
	return current;
}

/** The static member path a read reaches from its binding: `items.length` → items + ["length"]. */
function readPath(sourceCode: SourceCode, identifier: Identifier): ReadPath | null {
	const root = resolveVariable(sourceCode, identifier);
	if (root === null) return null;
	const segments: string[] = [];
	let current: Node = identifier;
	let parent = current.parent;
	while (parent !== null) {
		if (
			parent.type === "ChainExpression" ||
			parent.type === "TSNonNullExpression" ||
			parent.type === "ParenthesizedExpression"
		) {
			current = parent;
		} else if (
			parent.type === "MemberExpression" &&
			parent.object === current &&
			!parent.computed &&
			parent.property.type === "Identifier"
		) {
			segments.push(parent.property.name);
			current = parent;
		} else {
			break;
		}
		parent = current.parent;
	}
	return { root, segments };
}

/** The static path a dependency names, or null when it is not a plain member chain. */
function dependencyPath(sourceCode: SourceCode, dependency: Node): ReadPath | null {
	const node = unwrapExpression(dependency);
	if (node.type === "Identifier") {
		const root = resolveVariable(sourceCode, node);
		return root === null ? null : { root, segments: [] };
	}
	if (node.type !== "MemberExpression" || node.computed || node.property.type !== "Identifier") {
		return null;
	}
	const object = dependencyPath(sourceCode, node.object);
	if (object === null) return null;
	return { root: object.root, segments: [...object.segments, node.property.name] };
}

function covers(dependency: ReadPath, read: ReadPath): boolean {
	return (
		dependency.root === read.root &&
		dependency.segments.every((segment, index) => read.segments[index] === segment)
	);
}

/**
 * The exact tier: one unconditional call to a setter that nothing else calls,
 * copying bindings other than its own state, each covered by an explicit
 * dependency.
 */
function isExactCopy(
	sourceCode: SourceCode,
	effect: ESTree.CallExpression,
	scan: EffectScan,
): boolean {
	if (scan.guarded || scan.calls.length !== 1) return false;
	const [{ setter, call }] = scan.calls;
	if (call.arguments.length !== 1) return false;
	const setterCalls = setter.variable.references.filter(isSetterCall);
	if (setterCalls.length !== 1) return false;
	const dependencies = effect.arguments[1];
	if (dependencies?.type !== "ArrayExpression") return false;
	const dependencyPaths: ReadPath[] = [];
	for (const element of dependencies.elements) {
		if (element === null || element.type === "SpreadElement") return false;
		const path = dependencyPath(sourceCode, element);
		if (path === null) return false;
		dependencyPaths.push(path);
	}
	return scan.reads.every((identifier) => {
		const read = readPath(sourceCode, identifier);
		if (read === null) return false;
		if (read.root.defs.some((definition) => definition.node === setter.declarator)) return false;
		return dependencyPaths.some((dependency) => covers(dependency, read));
	});
}

function reviewEnabled(options: readonly unknown[] | undefined): boolean {
	const [option] = options ?? [];
	return (
		typeof option === "object" &&
		option !== null &&
		"review" in option &&
		option.review === true
	);
}

/** Reject effects that only copy render inputs into local state of the same component. */
export const noEffectDerivedStateRule = defineRule({
	meta: {
		type: "problem",
		docs: {
			description:
				"Disallow useEffect callbacks that only copy render inputs into local useState of the same component.",
		},
		messages: {
			derivedState:
				"This effect only copies render inputs into `{{setter}}` state, which can cause an extra render. Calculate the value during render instead: `const total = items.length` replaces `useEffect(() => setTotal(items.length), [items])`. To compare with the previous value, store it while rendering. Keep effects for synchronization with external systems.",
			derivedStateCandidate:
				"This effect may only copy render inputs into `{{setter}}` state. If it starts a session (a dialog opening, a draft resetting), set the value in the event that opens it or key the draft by its session. Otherwise calculate it during render, or pass it to `useState` as the initial value.",
		},
		schema: [
			{
				type: "object",
				properties: {
					review: { type: "boolean" },
				},
				additionalProperties: false,
			},
		],
		defaultOptions: [{ review: false }],
	},
	createOnce(context) {
		return {
			CallExpression(node) {
				if (node.callee.type === "Super" || node.callee.type === "V8IntrinsicExpression") return;
				if (reactExportName(context.sourceCode, node.callee) !== "useEffect") return;
				const [callback] = node.arguments;
				if (callback === undefined) return;
				const host = enclosingFunction(node);
				if (host === null) return;
				const scan = scanDerivedState(context.sourceCode, callback, host);
				if (scan === null) return;
				const setter = scan.calls[0].setter.variable.name;
				if (isExactCopy(context.sourceCode, node, scan)) {
					context.report({ node, messageId: "derivedState", data: { setter } });
				} else if (reviewEnabled(context.options)) {
					context.report({ node, messageId: "derivedStateCandidate", data: { setter } });
				}
			},
		};
	},
});
