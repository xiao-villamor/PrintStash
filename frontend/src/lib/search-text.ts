/**
 * Text as a person searches it: accents, case and the shape of an apostrophe do
 * not separate two spellings. What is shown keeps its own spelling. The backend
 * folds the same way in `printstash_core.search.folding`.
 */
export function searchText(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .normalize("NFC")
    .replace(/[’‘ʼ′`´]/g, "'")
    .toLowerCase()
    .replaceAll("ß", "ss")
    .trim();
}
