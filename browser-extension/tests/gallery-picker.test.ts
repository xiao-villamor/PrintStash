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
  const covers = options.map((option) => option.querySelector("button")!);
  const marked = () =>
    options.flatMap((option, index) => (option.hasAttribute("data-cover") ? [index] : []));
  const bulk = element.querySelector<HTMLButtonElement>(".gallery-toggle")!;
  return { element, selectedImages, options, inputs, covers, marked, bulk };
}

describe("gallery picker", () => {
  it("shows the same photo at its published preview size", () => {
    const previewUrl = "https://media.example.com/small.png";
    const gallery = galleryPicker([{ ...images[0], previewUrl }]);
    expect(gallery.element.querySelector("img")?.src).toBe(previewUrl);
    expect(gallery.selectedImages()[0].url).toBe(images[0].url);
  });

  it("does not select new or previously excluded photos on restore", () => {
    const { selectedImages } = galleryPicker([...images].reverse(), ["image-1", "image-3"]);
    expect(selectedImages().map((image) => image.id)).toEqual(["image-1", "image-3"]);
    expect(galleryPicker(images, []).selectedImages()).toEqual([]);
  });

  it("names each image for assistive technology", () => {
    const { inputs, covers } = picker();
    expect(inputs.map((input) => input.getAttribute("aria-label"))).toEqual([
      "Image 1",
      "Image 2",
      "Image 3",
    ]);
    expect(covers[2].getAttribute("aria-label")).toBe("Use image 3 as the cover");
  });

  it("marks the chosen cover and follows the choice", () => {
    const { covers, marked, selectedImages } = picker();
    expect(marked()).toEqual([0]);
    covers[2].click();
    expect(marked()).toEqual([2]);
    expect(covers[2].textContent).toBe("Cover");
    expect(selectedImages()[0]?.id).toBe("image-3");
  });

  it("includes an image chosen as the cover", () => {
    const { inputs, covers, marked, bulk } = picker();
    bulk.click();
    covers[1].click();
    expect(inputs[1].checked).toBe(true);
    expect(marked()).toEqual([1]);
  });

  it("moves the mark when the cover image is left out, and clears it with no images", () => {
    const { inputs, marked, bulk } = picker();
    inputs[0].click();
    expect(marked()).toEqual([1]);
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
