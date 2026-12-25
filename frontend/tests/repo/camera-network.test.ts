/** Chromium starts after the camera fixture's host link has settled. */
import { expect, it } from "vitest";
import { cameraAddressPending } from "../e2e-real/camera-network";

const peer = "fe800000000000000000000000000001 11 40 20";
const unrelated = "fe800000000000000000000000000002 17 40 20 40 other";

it.each(["40", "c0"])("waits for tentative address flags %s on the camera link", (flags) => {
  expect(cameraAddressPending(17, `${unrelated}\n${peer} ${flags} camera\n`)).toBe(true);
});

it.each(["", unrelated, `${peer} 80 camera\n${unrelated}`])(
  "leaves ready or IPv4-only links alone: %s",
  (addresses) => {
    expect(cameraAddressPending(17, addresses)).toBe(false);
  },
);
