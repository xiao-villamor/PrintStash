/** Spool labels carry the app language's own punctuation, and follow a language switch. */
import "@testing-library/jest-dom/vitest";
import { act, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrintJobSpools } from "@/components/print-job-spools";
import { setLocale } from "@/lib/locale";
import { renderApp } from "@/test-support/render";

describe("PrintJobSpools", () => {
  it("uses the app locale punctuation in spool labels", () => {
    renderApp(
      <PrintJobSpools
        planned={[
          { tool_index: 0, spool_id: 1, spool_name: "PLA", spool_filament_id: null },
          { tool_index: null, spool_id: 2, spool_name: null, spool_filament_id: null },
        ]}
        reported={[
          { provider: "spoolman", spool_id: 1, spool_name: "PLA", spool_filament_id: null },
        ]}
      />,
    );
    expect(screen.getByText("Planned spools:")).toBeVisible();
    expect(screen.getByText("Tool 0: PLA (#1) · #2")).toBeVisible();

    act(() => setLocale("zh-CN"));

    expect(screen.getByText("计划使用的料盘：")).toBeVisible();
    expect(screen.getByText("耗材通道 0：PLA (#1) · #2")).toBeVisible();
    expect(screen.getByText("打印机报告的 Spoolman 料盘编号（未经验证）：")).toBeVisible();
    expect(screen.getByText("#1")).toBeVisible();
  });
});
