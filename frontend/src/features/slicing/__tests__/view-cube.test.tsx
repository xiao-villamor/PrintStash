/** Navigation uses the plate camera's orientation even when the scene cannot render in tests. */
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { OrthographicCamera } from "three";
import { describe, expect, it } from "vitest";
import english from "../messages/en.json";
import spanish from "../messages/es.json";
import type { View } from "../plate";
import { ViewCube, type ViewCubeHandle } from "../view-cube";

function setup(messages = english) {
  const ref = createRef<ViewCubeHandle>();
  const camera = new OrthographicCamera(-1, 1, 1, -1, 1, 2500);
  camera.up.set(0, 0, 1);
  function aim(x: number, y: number, z: number) {
    camera.position.set(x, y, z);
    camera.lookAt(0, 0, 0);
    ref.current?.update(camera);
  }
  function view(name: View) {
    if (name === "top") aim(0, -0.01, 500);
    if (name === "front") aim(0, -500, 0);
    if (name === "rear") aim(0, 500, 0);
    if (name === "right") aim(500, 0, 0);
    if (name === "left") aim(-500, 0, 0);
    if (name === "bottom") aim(0, -0.01, -500);
  }
  render(<ViewCube ref={ref} text={(key) => messages[key]} view={view} />);
  function panAndZoom() {
    camera.position.set(200, 300, -150);
    camera.zoom = 2;
    camera.updateProjectionMatrix();
    ref.current?.update(camera);
  }
  return { aim, user: userEvent.setup(), panAndZoom };
}

function face(name: string) {
  return screen.getByRole("button", { name: `Camera views · ${name}` });
}

describe("Plate view cube", () => {
  it("shows the three visible faces of a real plate camera", () => {
    const { aim } = setup();
    aim(122, -390, 340);
    expect(screen.getAllByRole("button")).toHaveLength(3);
    expect(within(face("Top")).getByText("Top")).toBeVisible();
    expect(within(face("Front")).getByText("Front")).toBeVisible();
    expect(within(face("Right")).getByText("Right")).not.toBeVisible();
  });

  it("follows the camera to the underside of the plate", () => {
    const { aim } = setup();
    aim(122, -390, 340);
    aim(-122, 390, -340);
    expect(screen.getAllByRole("button")).toHaveLength(3);
    expect(face("Left")).toBeVisible();
    expect(face("Back")).toBeVisible();
    expect(face("Bottom")).toBeVisible();
  });

  it("snaps the focused face with the keyboard", async () => {
    const { aim, user } = setup();
    aim(122, -390, 340);
    await user.tab();
    expect(face("Top")).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(face("Top")).toHaveAttribute("aria-pressed", "true");
    expect(face("Top")).toHaveFocus();
    await user.tab();
    expect(face("Front")).toHaveFocus();
    await user.keyboard(" ");
    expect(face("Front")).toHaveAttribute("aria-pressed", "true");
  });

  it("reaches the far side through the adjacent faces", async () => {
    const { aim, user } = setup();
    aim(0, -0.01, 500);
    expect(screen.getAllByRole("button")).toHaveLength(5);
    expect(screen.queryByRole("button", { name: /Bottom/ })).toBeNull();
    await user.click(face("Front"));
    await user.click(face("Bottom"));
    expect(face("Bottom")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /Top/ })).toBeNull();
  });

  it("snaps to each side from a neighboring camera view", async () => {
    const { aim, user } = setup();
    aim(0, -0.01, 500);
    for (const name of ["Right", "Back", "Left", "Front"]) {
      await user.click(face(name));
      expect(face(name)).toHaveAttribute("aria-pressed", "true");
    }
  });

  it("keeps the selected face through a camera pan with zoom", async () => {
    const { aim, user, panAndZoom } = setup();
    aim(122, -390, 340);
    await user.click(face("Front"));
    panAndZoom();
    expect(face("Front")).toHaveFocus();
    expect(face("Front")).toHaveAttribute("aria-pressed", "true");
  });

  it("fits both Spanish captions in the default isometric view", () => {
    const { aim } = setup(spanish);
    aim(122, -390, 340);
    expect(screen.getByText("Superior")).toBeVisible();
    expect(screen.getByText("Frontal")).toBeVisible();
    expect(screen.getByText("Derecha")).not.toBeVisible();
    expect(screen.getByTitle("Derecha")).toBeVisible();
  });

  it("names each camera control in the active locale", () => {
    const { aim } = setup(spanish);
    aim(0, -500, 10);
    const group = screen.getByRole("group", { name: "Vistas de cámara" });
    const front = within(group).getByRole("button", { name: "Vistas de cámara · Frontal" });
    expect(within(front).getByText("Frontal")).toBeVisible();
  });

  it("keeps camera controls unavailable until the first draw", () => {
    setup();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
