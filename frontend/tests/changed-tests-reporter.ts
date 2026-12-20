import { DefaultReporter } from "vitest/node";

/** A successful --changed run can have no files or only skipped tests. */
export default class ChangedTestsReporter extends DefaultReporter {
  override onTestRunEnd(...args: Parameters<DefaultReporter["onTestRunEnd"]>) {
    const [modules, errors, reason] = args;
    const empty =
      reason === "passed" &&
      errors.length === 0 &&
      modules.every((module) => module.children.allTests("passed").next().done);

    // The default no-files message explicitly promises exit 0.
    if (!empty || modules.length > 0) super.onTestRunEnd(...args);
    if (empty) {
      console.error(
        "No changed tests ran. Run a specific file with pnpm exec vitest run <test-file>.",
      );
      process.exitCode = 2;
    }
  }
}
