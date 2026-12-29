import { useEffect, useRef, type RefObject } from "react";

/** An image showing a photo held in memory, released when it changes or the image goes. */
export function usePhotoSource(photo: Blob | null): RefObject<HTMLImageElement | null> {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!photo || !image.current) return;
    const url = URL.createObjectURL(photo);
    image.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [photo]);
  return image;
}
