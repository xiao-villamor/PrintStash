import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import type { FullConfig, Reporter, TestCase } from "@playwright/test/reporter";

export default class ServerLogReporter implements Reporter {
  private log = join("test-results", "servers.log");

  onBegin({ configFile }: Pick<FullConfig, "configFile">) {
    if (configFile) this.log = join(dirname(configFile), "test-results", "servers.log");
  }

  printsToStdio() {
    return false;
  }

  onStdOut(chunk: string | Buffer, test: void | Pick<TestCase, "id">) {
    this.keep(chunk, test);
  }

  onStdErr(chunk: string | Buffer, test: void | Pick<TestCase, "id">) {
    this.keep(chunk, test);
  }

  private keep(chunk: string | Buffer, test: void | Pick<TestCase, "id">) {
    if (test) return;
    mkdirSync(dirname(this.log), { recursive: true });
    appendFileSync(this.log, chunk);
  }
}
