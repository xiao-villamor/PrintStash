/** The gallery picker marks the chosen cover on its image and fades images in as they decode. */
import { describe, expect, it } from "vitest";
import { galleryPicker } from "../gallery-picker.ts";
import type { SourceGalleryImage } from "../source-gallery.ts";

const images: SourceGalleryImage[] = [1, 2, 3].map((n) => ({
  id: `image-${n}`,
  url: `https://media.example.com/${n}.png`,
  filename: `${n}.png`,
}));

function picker() {
  const { element, selectedImages } = galleryPicker(images);
  document.body.replaceChildren(element);
  const options = [...element.querySelectorAll<HTMLElement>(".gallery-option")];
  const inputs = options.map((option) => option.querySelector("input")!);
  const cover = element.querySelector("select")!;
  const marked = () =>
    options.flatMap((option, index) => (option.hasAttribute("data-cover") ? [index] : []));
  return { element, selectedImages, options, inputs, cover, marked };
}

describe("gallery picker", () => {
  it("names each image for assistive technology and shows its number", () => {
    const { options, inputs } = picker();
    expect(inputs.map((input) => input.getAttribute("aria-label"))).toEqual([
      "Image 1",
      "Image 2",
      "Image 3",
    ]);
    expect(options[2].querySelector(".gallery-caption")!.textContent).toBe("3Cover");
  });

  it("marks the chosen cover and follows the choice", () => {
    const { cover, marked, selectedImages } = picker();
    expect(marked()).toEqual([0]);
    cover.value = "image-3";
    cover.dispatchEvent(new Event("change"));
    expect(marked()).toEqual([2]);
    expect(selectedImages()[0]?.id).toBe("image-3");
  });

  it("moves the mark when the cover image is left out, and clears it with no images", () => {
    const { element, inputs, marked } = picker();
    inputs[0].click();
    expect(marked()).toEqual([1]);
    const bulk = element.querySelector<HTMLButtonElement>("button")!;
    bulk.click();
    // Selecting the rest keeps the cover that replaced the left-out image.
    expect(marked()).toEqual([1]);
    bulk.click();
    expect(inputs.every((input) => !input.checked)).toBe(true);
    expect(marked()).toEqual([]);
  });

  it("reveals an image once it has loaded", () => {
    const { options } = picker();
    const image = options[0].querySelector("img")!;
    expect(image.dataset.loaded).toBeUndefined();
    image.dispatchEvent(new Event("load"));
    expect(image.dataset.loaded).toBe("true");
  });
});
