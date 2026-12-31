/** The Server GPU card tells an administrator whether the API can reach a GPU. */
import { useQuery } from "@tanstack/react-query";
import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { GpuServerStatus } from "../gpu-server-status";
import { settingsComputeOptions } from "@/lib/queries/settings-system";
import { aComputeStatus } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";

function Card() {
  return <GpuServerStatus read={useQuery(settingsComputeOptions())} />;
}

describe("GpuServerStatus", () => {
  it("shows the reachable device with its capabilities", async () => {
    renderApp(<Card />, { routes: { "GET /api/v1/system/compute": json(aComputeStatus()) } });

    expect(await screen.findByText("GPU found")).toBeInTheDocument();
    expect(screen.getByText("NVIDIA GeForce RTX 4070")).toBeInTheDocument();
    expect(screen.getByText("Vulkan")).toBeInTheDocument();
    expect(screen.getByText("0x10de / 0x2786")).toBeInTheDocument();
    expect(screen.getByText("256 MB of 1 GB in use")).toBeInTheDocument();
    expect(
      screen.getByText("42 done · 1 waiting · 3 done by the processor instead"),
    ).toBeInTheDocument();
    expect(screen.getByText("Preview images").parentElement).toHaveTextContent("Available");
    expect(screen.getByText("AI Search by meaning").parentElement).toHaveTextContent(
      "Not tested on this GPU yet",
    );
  });

  it("explains why no GPU is reachable", async () => {
    renderApp(<Card />, {
      routes: {
        "GET /api/v1/system/compute": json(
          aComputeStatus({
            device: null,
            capabilities: [
              { operation: "render", available: false, reason: "runtime_missing" },
              { operation: "dense", available: false, reason: "runtime_missing" },
              { operation: "sparse", available: false, reason: "runtime_missing" },
            ],
          }),
        ),
      },
    });

    expect(await screen.findByText("No GPU in use")).toBeInTheDocument();
    expect(
      screen.getByText(/does not include GPU support · The processor does this work instead/),
    ).toBeInTheDocument();
    expect(screen.queryByText("Device")).not.toBeInTheDocument();
  });

  it("shows a reachable device that no operation uses yet, with the reason", async () => {
    renderApp(<Card />, {
      routes: {
        "GET /api/v1/system/compute": json(
          aComputeStatus({
            capabilities: [{ operation: "render", available: false, reason: "unqualified" }],
          }),
        ),
      },
    });

    expect(await screen.findByText("GPU found")).toBeInTheDocument();
    expect(screen.getByText("NVIDIA GeForce RTX 4070")).toBeInTheDocument();
    expect(
      screen.getByText(/Not tested on this GPU yet · The processor does this work instead/),
    ).toBeInTheDocument();
  });

  it("reports a failed read instead of claiming there is no GPU", async () => {
    renderApp(<Card />, {
      routes: { "GET /api/v1/system/compute": json({ detail: "boom" }, 500) },
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not read the server's GPU status.",
    );
    expect(screen.queryByText("No GPU in use")).not.toBeInTheDocument();
  });
});
