import { resolve } from "node:path";

// The real backend and its short-lived gateway share only the test data root.
export const connectDirectory = resolve(
  process.env.PLAYWRIGHT_REAL_DATA_DIR ?? "tests/e2e-real/.data",
  "sockets",
);
