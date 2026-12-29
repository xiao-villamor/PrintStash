import type { ESTree, Scope, SourceCode, Variable } from "@oxlint/plugins";

type Node = ESTree.Node;

const REACT_MODULE = "react";

export type FunctionNode = ESTree.ArrowFunctionExpression | ESTree.Function;
export type Identifier = Extract<Node, { type: "Identifier" }>;
export type StateSetter = { variable: Variable; declarator: ESTree.VariableDeclarator };

export function resolveVariable(sourceCode: SourceCode, identifier: Identifier): Variable | null {
	let scope: Scope | null = sourceCode.getScope(identifier);
	while (scope !== null) {
		const variable = scope.set.get(identifier.name);
		if (variable !== undefined) return variable;
		scope = scope.upper;
	}
	return null;
}

export function isGlobal(sourceCode: SourceCode, identifier: Identifier): boolean {
	const variable = resolveVariable(sourceCode, identifier);
	return variable === null || variable.defs.length === 0;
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
export function reactExportName(sourceCode: SourceCode, callee: ESTree.Expression): string | null {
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

export function isFunctionNode(node: Node): node is FunctionNode {
	return (
		node.type === "ArrowFunctionExpression" ||
		node.type === "FunctionDeclaration" ||
		node.type === "FunctionExpression"
	);
}

export function enclosingFunction(node: Node): FunctionNode | null {
	let current: Node | null = node.parent;
	while (current !== null) {
		if (isFunctionNode(current)) return current;
		current = current.parent;
	}
	return null;
}

/** Resolves a callee to the setter of a `[value, setValue] = useState(...)` declared in `host`. */
export function localStateSetter(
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

/** The callback of a `useEffect` call, whatever name React's export was imported under. */
export function effectCallback(
	sourceCode: SourceCode,
	node: ESTree.CallExpression,
): FunctionNode | null {
	if (node.callee.type === "Super" || node.callee.type === "V8IntrinsicExpression") return null;
	if (reactExportName(sourceCode, node.callee) !== "useEffect") return null;
	const [callback] = node.arguments;
	return callback !== undefined && isFunctionNode(callback) ? callback : null;
}
