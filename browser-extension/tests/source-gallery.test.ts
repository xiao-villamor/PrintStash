/** Publication images stay scoped, bounded and anonymous in extension transport. */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  sourceGallery,
  readSourceGalleryInMainWorld,
  downloadSourceImage,
} from "../source-gallery.ts";
const page = "https://www.thingiverse.com/thing:1234";
describe("source gallery", () => {
  it("deduplicates a publication image without persisting signed URL material", async () => {
    const images = await sourceGallery(page, [
      "https://cdn.thingiverse.com/a.jpg?token=temporary",
      "https://resize.thingiverse.com/?src=https%3A%2F%2Fcdn.thingiverse.com%2Fa.jpg",
    ]);
    expect(images).toHaveLength(1);
    expect(images[0].id).toMatch(/^[a-f0-9]{64}$/);
    expect(images[0].id).toBe(
      (await sourceGallery(page, ["https://cdn.thingiverse.com/a.jpg?token=rotated"]))[0].id,
    );
  });
  it("keeps each Thingiverse image that the resize service wraps as url", async () => {
    const images = await sourceGallery(page, [
      "https://resize.thingiverse.com/?url=https://cdn.thingiverse.com/assets/1c/IMG_6322.jpeg&w=200&h=150&fit=inside",
      "https://resize.thingiverse.com/?url=https://cdn.thingiverse.com/assets/80/IMG_6323.jpeg&w=200&h=150&fit=inside",
      "https://resize.thingiverse.com/?url=https://cdn.thingiverse.com/assets/1c/IMG_6322.jpeg&w=1024&h=1024&fit=in",
    ]);
    expect(images.map((image) => image.url)).toEqual([
      "https://cdn.thingiverse.com/assets/1c/IMG_6322.jpeg",
      "https://cdn.thingiverse.com/assets/80/IMG_6323.jpeg",
    ]);
  });
  const mmfPage = "https://www.myminifactory.com/object/3d-print-cable-holder-64397";
  const mmfPhoto = (folder: string, width: number) =>
    `https://images2.myminifactory.com/insecure/rt:fill-down/w:${width}/h:${width}/el:1/plain/https://assets.myminifactory.com/object-images/${folder}/images/photo.jpg`;
  it("keeps only current MyMiniFactory slides when metadata includes old photos", async () => {
    const viewer = document.createElement("section");
    viewer.innerHTML = `<div class="slick-slide"><img class="prdimg-gallery" alt="Vase image" src="${mmfPhoto("front", 720)}"></div>
      <div class="slick-slide slick-cloned"><img class="prdimg-gallery" alt="Vase image" src="${mmfPhoto("clone", 720)}"></div>
      <script type="application/ld+json">{"@type":"CreativeWork","image":["${mmfPhoto("old", 1000)}","${mmfPhoto("front", 1000)}"]}</script>`;
    document.body.append(viewer);
    try {
      const photos = await sourceGallery(mmfPage, readSourceGalleryInMainWorld("myminifactory"));
      expect(photos.map(({ url }) => url)).toEqual([mmfPhoto("front", 1000)]);
    } finally {
      viewer.remove();
    }
  });
  it("combines MyMiniFactory slide and metadata sizes in gallery order", async () => {
    const slides = [mmfPhoto("front", 720), mmfPhoto("back", 720)];
    const images = await sourceGallery(mmfPage, [
      ...slides,
      mmfPhoto("back", 1000),
      mmfPhoto("front", 1000),
      mmfPhoto("front", 720),
    ]);
    expect(images.map(({ url }) => url)).toEqual([mmfPhoto("front", 1000), mmfPhoto("back", 1000)]);
    expect(images.map(({ id }) => id)).toEqual(
      (await sourceGallery(mmfPage, slides)).map(({ id }) => id),
    );
  });
  it("keeps MyMiniFactory images with the same filename in different folders", async () => {
    const images = await sourceGallery(mmfPage, [mmfPhoto("one", 720), mmfPhoto("two", 720)]);
    expect(images).toHaveLength(2);
    expect(images[0].id).not.toBe(images[1].id);
  });
  it.each([404, 410, 500, 502, 503, 504])(
    "recovers an unavailable MyMiniFactory resize from its matching slide (%s)",
    async (status) => {
      const slide = mmfPhoto("pot", 720);
      const large = mmfPhoto("pot", 1000);
      const [image] = await sourceGallery(mmfPage, [slide, large, mmfPhoto("other", 720)]);
      const requests: string[] = [];
      const file = await downloadSourceImage(image, undefined, async (input, init) => {
        requests.push(String(input));
        expect(init).toMatchObject({ credentials: "omit", redirect: "error" });
        return input === large
          ? new Response(null, { status })
          : new Response("slide", { headers: { "Content-Type": "image/jpeg" } });
      });
      expect(requests).toEqual([large, slide]);
      expect(await file.file.text()).toBe("slide");
      expect(file.id).toBe(image.id);
    },
  );
  it.each([401, 403, 429])(
    "keeps access refusal final for a gallery photo (%s)",
    async (status) => {
      const [image] = await sourceGallery(mmfPage, [mmfPhoto("pot", 720), mmfPhoto("pot", 1000)]);
      const requests: string[] = [];
      await expect(
        downloadSourceImage(image, undefined, async (input) => {
          requests.push(String(input));
          return new Response(null, { status });
        }),
      ).rejects.toMatchObject({ diagnosticCode: "capture_gallery_failed" });
      expect(requests).toEqual([mmfPhoto("pot", 1000)]);
    },
  );
  it("keeps previews on the same origin as the selected photo", async () => {
    const [image] = await sourceGallery(mmfPage, [
      mmfPhoto("front", 720).replace("images2.", "images."),
      mmfPhoto("front", 1000),
    ]);
    expect(image.url).toBe(mmfPhoto("front", 1000));
    expect(image.previewUrl).toBeUndefined();
  });
  it("drops a Thingiverse resize URL that wraps no CDN image", async () => {
    expect(
      await sourceGallery(page, [
        "https://resize.thingiverse.com/?w=200",
        "https://resize.thingiverse.com/?url=https://evil.test/a.jpeg",
      ]),
    ).toEqual([]);
  });
  it("rejects arbitrary hosts and unsafe image URLs", async () => {
    expect(
      await sourceGallery(page, [
        "http://cdn.thingiverse.com/a.png",
        "https://cdn.thingiverse.com:444/a.png",
        "https://user@cdn.thingiverse.com/a.png",
        "https://cdn.thingiverse.com.evil.test/a.png",
        "http://127.0.0.1/private",
        "https://cdn.thingiverse.com/a.png#secret",
        "javascript:alert(1)",
      ]),
    ).toEqual([]);
  });
  it("does not silently truncate an oversized gallery", async () => {
    await expect(
      sourceGallery(
        page,
        Array.from({ length: 65 }, (_, i) => `https://cdn.thingiverse.com/${i}.png`),
      ),
    ).rejects.toThrow("64");
  });
  it("includes lazy Creality gallery photos without recommended models", async () => {
    const gallery = document.createElement("div");
    const source = "https://pic2-cdn.creality.com/comp/model";
    gallery.innerHTML = `<div class="model-gallery">
      <div class="swiper-cover"><div class="swiper-slide"><div class="cover">
        <img class="normal" src="${source}/front.webp?size=large">
      </div></div></div>
      <div class="swiper-thumb"><img class="normal" src="${source}/front.webp?size=small">
        <img class="normal" src="${source}/back.webp?size=small">
      </div></div>
      <div class="swiper-slide"><div class="cover"><img src="${source}/other.webp"></div></div>`;
    document.body.append(gallery);
    try {
      const images = await sourceGallery(
        "https://www.crealitycloud.com/model-detail/stand",
        readSourceGalleryInMainWorld("crealitycloud"),
      );
      expect(images.map(({ url }) => url)).toEqual([
        `${source}/front.webp?size=large`,
        `${source}/back.webp?size=small`,
      ]);
    } finally {
      gallery.remove();
    }
  });
  it("reads the full Cults slideshow without its preview, 3D viewer or recommendations", () => {
    const pane = document.createElement("section");
    const origin = "https://fbi.cults3d.com/uploaders/1/illustration-file";
    const preview = "https://images.cults3d.com/preview.jpg";
    pane.innerHTML = `<div class="product__pane"><dialog class="slides">
      <div class="slides__slide__image"><img data-src="${origin}/one/front.gif" src=""></div>
      <div class="slides__slide__image"><img src="${origin}/two/back.jpg"></div>
      <div class="scrub-image"><img src="${origin}/render.png"></div>
      </dialog></div>
      <div class="slides__slide__image"><img src="${origin}/other.png"></div>
      <script type="application/ld+json">{"@type":"Product","image":"${preview}"}</script>`;
    document.body.append(pane);
    try {
      expect(readSourceGalleryInMainWorld("cults")).toEqual([
        `${origin}/one/front.gif`,
        `${origin}/two/back.jpg`,
      ]);
    } finally {
      pane.remove();
    }
  });
  it("keeps only Thangs model photos", () => {
    const viewer = document.createElement("section");
    const slide = (
      name: string,
    ) => `<div class="swiper-wrapper"><div class="ModelImageCarousel_Slide-1">
      <span class="ProfilePicture"><img src="https://thangs.com/avatar.png"></span>
      <img class="ModelThumbnail_img-1" src="https://thangs.com/${name}.png">
    </div></div>`;
    viewer.innerHTML = `<div class="ImageViewer_Images-1">${slide("model")}${slide("back")}</div>${slide("other")}`;
    document.body.append(viewer);
    try {
      expect(readSourceGalleryInMainWorld("thangs")).toEqual([
        "https://thangs.com/model.png",
        "https://thangs.com/back.png",
      ]);
    } finally {
      viewer.remove();
    }
  });
  it("extracts only publication thumbnails without recommendations or avatars", () => {
    const previous = document.body.innerHTML;
    document.body.innerHTML =
      '<div class="CarouselThumbnails__carouselThumb"><img src="https://cdn.thingiverse.com/part.jpg"></div><img src="https://cdn.thingiverse.com/avatar.jpg"><div class="recommendation"><img src="https://cdn.thingiverse.com/other.jpg"></div>';
    try {
      expect(readSourceGalleryInMainWorld("thingiverse")).toEqual([
        "https://cdn.thingiverse.com/part.jpg",
      ]);
    } finally {
      document.body.innerHTML = previous;
    }
  });
  it("downloads an image without cookies or redirects", async () => {
    const [image] = await sourceGallery(page, ["https://cdn.thingiverse.com/a.png"]);
    let request: RequestInit | undefined;
    const actual = await downloadSourceImage(image, undefined, async (_url, init) => {
      request = init;
      return new Response(new Uint8Array([1, 2, 3]), {
        headers: { "Content-Type": "image/png", "Content-Length": "3" },
      });
    });
    expect(request).toMatchObject({ credentials: "omit", redirect: "error" });
    expect(actual.mediaType).toBe("image/png");
    expect([...new Uint8Array(await actual.file.arrayBuffer())]).toEqual([1, 2, 3]);
  });
  describe("gallery conversion", () => {
    const image = {
      id: "img",
      filename: "source-image-1",
      url: "https://cdn.thingiverse.com/a.jpg",
    };
    const avif = async () => new Response("image", { headers: { "Content-Type": "image/avif" } });
    afterEach(() => vi.unstubAllGlobals());

    it.each(["decoder failure", "network error", "oversized response"])(
      "keeps a failed photo in image recovery (%s)",
      async (reason) => {
        vi.stubGlobal("createImageBitmap", async () => {
          throw new Error("private decoder detail");
        });
        const request = async () => {
          if (reason === "network error") throw new Error("private URL");
          if (reason === "oversized response")
            return new Response("image", {
              headers: {
                "Content-Type": "image/avif",
                "Content-Length": String(15 * 1024 * 1024 + 1),
              },
            });
          return avif();
        };
        await expect(downloadSourceImage(image, undefined, request)).rejects.toMatchObject({
          diagnosticCode: "capture_gallery_failed",
          message: expect.stringMatching(/^(?!.*private).*gallery image/i),
          recovery: "retry",
        });
      },
    );

    it("does not draw an oversized AVIF", async () => {
      const close = vi.fn();
      vi.stubGlobal("createImageBitmap", async () => ({ width: 5000, height: 5001, close }));
      await expect(downloadSourceImage(image, undefined, avif)).rejects.toThrow("25 megapixels");
      expect(close).toHaveBeenCalledOnce();
    });

    it("cancels conversion after decoding", async () => {
      const controller = new AbortController();
      const close = vi.fn();
      vi.stubGlobal("createImageBitmap", async () => {
        controller.abort();
        return { width: 2, height: 2, close };
      });
      await expect(downloadSourceImage(image, controller.signal, avif)).rejects.toMatchObject({
        name: "AbortError",
      });
      expect(close).toHaveBeenCalledOnce();
    });

    it("checks the size of the converted image", async () => {
      vi.stubGlobal("createImageBitmap", async () => ({ width: 2, height: 2, close: () => {} }));
      vi.stubGlobal(
        "OffscreenCanvas",
        class {
          getContext() {
            return { drawImage: () => {} };
          }
          async convertToBlob() {
            return { type: "image/png", size: 15 * 1024 * 1024 + 1 };
          }
        },
      );
      await expect(downloadSourceImage(image, undefined, avif)).rejects.toThrow("15 MiB");
    });
  });
  it("rejects a challenge page instead of storing it as an image", async () => {
    const [image] = await sourceGallery(page, ["https://cdn.thingiverse.com/a.png"]);
    await expect(
      downloadSourceImage(
        image,
        undefined,
        async () => new Response("challenge", { headers: { "Content-Type": "text/html" } }),
      ),
    ).rejects.toThrow("supported gallery image");
  });
  it("enforces the image limit before reading an oversized response", async () => {
    const [image] = await sourceGallery(page, ["https://cdn.thingiverse.com/a.png"]);
    await expect(
      downloadSourceImage(
        image,
        undefined,
        async () =>
          new Response("image", {
            headers: {
              "Content-Type": "image/png",
              "Content-Length": String(15 * 1024 * 1024 + 1),
            },
          }),
      ),
    ).rejects.toThrow("transfer limit");
  });
});

it("reads the complete Printables image list without provider cookies", async () => {
  const { readPrintablesGallery } = await import("../source-gallery.ts");
  let sent: RequestInit | undefined;
  const images = await readPrintablesGallery(
    "https://www.printables.com/model/949852-part/files",
    undefined,
    async (_input, init) => {
      sent = init;
      return Response.json({
        data: {
          print: {
            id: "949852",
            images: Array.from({ length: 10 }, (_, i) => ({
              filePath: `media/prints/949852/images/${i}.jpg`,
            })),
          },
        },
      });
    },
  );
  expect(images).toHaveLength(10);
  expect(images[9].url).toBe("https://media.printables.com/media/prints/949852/images/9.jpg");
  expect(sent).toMatchObject({ credentials: "omit", redirect: "error" });
  expect(JSON.parse(String(sent?.body)).variables).toEqual({ id: "949852" });
});

it("rejects a Printables image outside the selected publication", async () => {
  const { readPrintablesGallery } = await import("../source-gallery.ts");
  await expect(
    readPrintablesGallery(
      "https://www.printables.com/model/949852-part/files",
      undefined,
      async () =>
        Response.json({
          data: {
            print: { id: "949852", images: [{ filePath: "media/prints/10/images/other.jpg" }] },
          },
        }),
    ),
  ).rejects.toThrow("invalid image path");
});

it("reads a Printables gallery stored under per-image folders", async () => {
  const { readPrintablesGallery } = await import("../source-gallery.ts");
  const path =
    "media/prints/0f67df45-4516-4e8d-b7a5-3e9e7604cf26/images/14416151_9dd4d85a-6944-4fe8-8c80-4ac3e8e2368c/thumbnail.png";
  const images = await readPrintablesGallery(
    "https://www.printables.com/model/1908169-clean-storage-boxes-16-sizes",
    undefined,
    async () => Response.json({ data: { print: { id: "1908169", images: [{ filePath: path }] } } }),
  );
  expect(images.map((image) => image.url)).toEqual([`https://media.printables.com/${path}`]);
});

it.each([
  ["a folder that is not a UUID", "media/prints/not-a-uuid/images/a.png"],
  [
    "an escape from the images folder",
    "media/prints/0f67df45-4516-4e8d-b7a5-3e9e7604cf26/images/../../10/images/a.png",
  ],
])("rejects a Printables image path with %s", async (_name, filePath) => {
  const { readPrintablesGallery } = await import("../source-gallery.ts");
  await expect(
    readPrintablesGallery("https://www.printables.com/model/949852-part", undefined, async () =>
      Response.json({ data: { print: { id: "949852", images: [{ filePath }] } } }),
    ),
  ).rejects.toThrow("invalid image path");
});
