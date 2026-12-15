/**
 * The name in the top left comes from the signed-in company, so every company sees its
 * own name (the colors are the shared default). Before sign-in, the product name shows.
 */
export const PRODUCT_NAME = "Smarter Tow Management";

const TRADE_WORDS = /^(towing|tow|recovery|wrecker|wrecking|auto|automotive|transport|roadside|services?|management|and|&)$/i;

export type BrandParts = { mark: string; lead: string; rest: string; label: string };

/** Split a company name into the bold lead ("BIG JAY'S") and the rest ("TOWING AND AUTO"). */
export function brandParts(name?: string | null): BrandParts {
  const label = (name ?? "").trim().replace(/\s+/g, " ") || PRODUCT_NAME;
  const words = label.split(" ");
  let cut = words.findIndex((word, index) => index > 0 && TRADE_WORDS.test(word));
  if (cut < 0) cut = 1;
  const leadWords = words.slice(0, cut);
  const letters = (word: string) => word.replace(/[^\p{L}\p{N}]/gu, "");
  const mark = (leadWords.length > 1
    ? leadWords.slice(0, 2).map(word => letters(word).charAt(0)).join("")
    : letters(leadWords[0]).slice(0, 2)).toUpperCase() || "ST";
  return { mark, lead: leadWords.join(" ").toUpperCase(), rest: words.slice(cut).join(" ").toUpperCase(), label };
}
