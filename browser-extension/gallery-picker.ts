import type { SourceGalleryImage } from "./source-gallery.ts";

export function galleryPicker(
  images: SourceGalleryImage[] | null,
  restoredIds?: readonly string[],
) {
  const element = document.createElement("fieldset");
  element.className = "publication-gallery";
  const legend = document.createElement("legend");
  element.append(legend);
  if (images === null) {
    legend.textContent = "Gallery unavailable";
    return { element, selectedImages: () => [] };
  }

  const grid = document.createElement("div");
  grid.className = "gallery-grid";
  const head = document.createElement("div");
  head.className = "page-head";
  const back = document.createElement("button");
  back.type = "button";
  back.className = "page-back";
  const backName = document.createElement("span");
  backName.className = "visually-hidden";
  backName.textContent = "Back";
  back.append(backName);
  const title = document.createElement("span");
  title.className = "page-name";
  const toggleAll = document.createElement("button");
  toggleAll.className = "text-button gallery-toggle";
  toggleAll.type = "button";
  head.append(back, title, toggleAll);
  legend.className = "visually-hidden";
  const orderHint = document.createElement("p");
  orderHint.className = "section-description";
  orderHint.textContent = "Choose which photo appears first after your cover.";
  orderHint.hidden = true;

  const options = images.map((image, index) => {
    const name = `Image ${index + 1}`;
    const option = document.createElement("label");
    option.className = "gallery-option";
    const thumbnail = document.createElement("img");
    thumbnail.alt = "";
    thumbnail.loading = "lazy";
    thumbnail.referrerPolicy = "no-referrer";
    // A decoded image fades in inside its fixed frame; a cached one shows at once.
    thumbnail.addEventListener("load", () => (thumbnail.dataset.loaded = "true"), { once: true });
    thumbnail.src = image.previewUrl ?? image.url;
    if (thumbnail.complete && thumbnail.naturalWidth > 0) thumbnail.dataset.loaded = "true";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = restoredIds?.includes(image.id) ?? true;
    input.setAttribute("aria-label", name);
    const cover = document.createElement("button");
    cover.type = "button";
    cover.className = "gallery-set-cover";
    const caption = document.createElement("span");
    caption.className = "gallery-caption";
    caption.append(input, cover);
    option.append(thumbnail, caption);
    grid.append(option);
    return { image, name, input, option, cover };
  });

  let coverId = restoredIds?.[0] ?? images[0]?.id;

  function update() {
    const included = options.filter(({ input }) => input.checked);
    // Leaving the cover out hands it to the first image still included.
    if (!included.some(({ image }) => image.id === coverId)) coverId = included[0]?.image.id;
    legend.textContent = `Images (${included.length} of ${options.length} selected)`;
    title.textContent = `${included.length} of ${options.length} images`;
    toggleAll.textContent = included.length === options.length ? "Select none" : "Select all";
    for (const { image, name, input, option, cover } of options) {
      const chosen = input.checked && image.id === coverId;
      option.toggleAttribute("data-cover", chosen);
      const localCover = !orderHint.hidden;
      cover.textContent = localCover
        ? chosen
          ? "First"
          : "Set first"
        : chosen
          ? "Cover"
          : "Set cover";
      cover.setAttribute("aria-pressed", String(chosen));
      cover.setAttribute(
        "aria-label",
        localCover
          ? `Show ${name.toLowerCase()} first after your cover`
          : `Use ${name.toLowerCase()} as the cover`,
      );
    }
  }

  for (const { image, input, cover } of options)
    cover.addEventListener("click", () => {
      input.checked = true;
      coverId = image.id;
      update();
    });
  toggleAll.addEventListener("click", () => {
    const select = options.some(({ input }) => !input.checked);
    for (const { input } of options) input.checked = select;
    update();
  });
  grid.addEventListener("change", update);
  element.append(head, orderHint, grid);
  update();

  return {
    element,
    setLocalCover(active: boolean) {
      orderHint.hidden = !active;
      update();
    },
    selectedImages() {
      const included = options.filter(({ input }) => input.checked).map(({ image }) => image);
      const first = included.find((image) => image.id === coverId);
      return first ? [first, ...included.filter((image) => image !== first)] : included;
    },
  };
}
