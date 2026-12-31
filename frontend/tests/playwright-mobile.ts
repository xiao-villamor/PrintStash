/** Opt-in touch profile. Playwright viewports and screenshots at CSS scale use logical pixels. */
export const PIXEL_9 = {
  viewport: { width: 412, height: 923 },
  deviceScaleFactor: 2.625,
  isMobile: true,
  hasTouch: true,
};

export const PIXEL_9_LANDSCAPE = {
  width: PIXEL_9.viewport.height,
  height: PIXEL_9.viewport.width,
};
