/**
 * Names often arrive as file stems (`skadis_ruler`).
 * Remove fused STL/3MF extensions from separated stems, keeping any numeric suffix.
 * Show `_` runs as spaces without changing the stored name. Every other character is the
 * author's own: `PLA+` and `A+B` lose their meaning without the plus sign.
 */
export function displayModelName(name: string): string {
  const fusedExtension = /^(.*[-_+ ].*[a-z0-9])(?:stl|3mf)(\d*)$/i.exec(name);
  const base = fusedExtension ? `${fusedExtension[1]} ${fusedExtension[2]}` : name;
  const shown = base.replace(/_+/g, " ").trim();
  return shown || name;
}
