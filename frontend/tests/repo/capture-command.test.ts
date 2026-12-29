/** A capture that reads its orders wrong shows another screen as if it were the one asked for. */
import { describe, expect, it } from "vitest";
import { readCapture, readStep, shotName, Usage } from "../../scripts/capture.ts";

describe("the capture command", () => {
  it("defaults to the desktop review size with the sidebar closed", () => {
    expect(readCapture(["http://localhost:3470/printers"])).toMatchObject({
      viewport: { width: 1920, height: 1080 },
      sidebar: "closed",
      scheme: "dark",
      steps: [],
    });
  });

  it("keeps the steps in order around the options", () => {
    const wanted = readCapture([
      "http://localhost:3470/",
      "click:button New Model",
      "--viewport",
      "1280x720",
      "press:Escape",
      "--scheme=light",
      "--sidebar=open",
      "--out=/captures",
    ]);

    expect(wanted).toMatchObject({
      out: "/captures",
      viewport: { width: 1280, height: 720 },
      scheme: "light",
      sidebar: "open",
    });
    expect(wanted.steps.map((step) => step.text)).toEqual([
      "click:button New Model",
      "press:Escape",
    ]);
  });

  it.each([
    ["click:button New Model", { role: "button", name: "New Model" }],
    ["hover:.library-model-card", { css: ".library-model-card" }],
    ["click:button", { css: "button" }],
    ["click:main button", { css: "main button" }],
  ])("finds the target of %s", (text, target) => {
    expect(readStep(text)).toMatchObject({ target });
  });

  it("leaves the value to fill out of the step's name", () => {
    expect(readStep("fill:Password=a=b")).toEqual({
      verb: "fill",
      label: "Password",
      value: "a=b",
      text: "fill:Password",
    });
  });

  it.each([
    [["not an address"]],
    [["file:///etc/passwd"]],
    [[]],
    [["http://localhost", "tap:button Save"]],
    [["http://localhost", "press:"]],
    [["http://localhost", "fill:Name"]],
    [["http://localhost", "--viewport=wide"]],
    [["http://localhost", "--scheme=blue"]],
    [["http://localhost", "--sidebar=half"]],
  ])("refuses %j", (args) => {
    expect(() => readCapture(args)).toThrow(Usage);
  });

  it("names the screenshots so that they sort in the order of the steps", () => {
    expect(shotName(3, "click:button New Model")).toBe("03-click-button-new-model.png");
  });
});
