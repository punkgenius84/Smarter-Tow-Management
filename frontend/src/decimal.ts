/** Exact decimal-string helpers. Values are never converted to JavaScript numbers. */

const DECIMAL = /^(\d+)(?:\.(\d+))?$/;

/** "" if `raw` is a non-negative decimal with at most `places` decimals, else a message. */
export function nonNegativeDecimalError(raw: string, places = 4): string {
  const value = raw.trim();
  if (!value) return "Enter a number.";
  const match = DECIMAL.exec(value);
  if (!match) return "Use digits only, with an optional decimal point (for example 125.00).";
  if ((match[2] ?? "").length > places) return `Use at most ${places} decimal places.`;
  return "";
}

/** Canonical form for comparing decimal strings: "0125.500" → "125.5", "3.000" → "3". */
export function normalizeDecimal(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  const match = DECIMAL.exec(String(value).trim());
  if (!match) return String(value);
  const whole = match[1].replace(/^0+(?=\d)/, "");
  const fraction = (match[2] ?? "").replace(/0+$/, "");
  return fraction ? `${whole}.${fraction}` : whole;
}

/** "125.00" + USD → "$125.00"; other currencies keep their code. The string is shown as stored. */
export function decimalMoney(value: string | null | undefined, currency: string): string {
  if (value === null || value === undefined || value === "") return "—";
  return currency === "USD" ? `$${value}` : `${value} ${currency}`;
}

/** Integer basis points as a percentage string without float math: 250 → "2.5%", 1000 → "10%". */
export function basisPointsPercent(bp: number): string {
  if (!Number.isSafeInteger(bp)) return `${bp} bp`;
  const sign = bp < 0 ? "-" : "";
  const digits = String(Math.abs(bp)).padStart(3, "0");
  const whole = digits.slice(0, -2).replace(/^0+(?=\d)/, "");
  const fraction = digits.slice(-2).replace(/0+$/, "");
  return `${sign}${whole}${fraction ? `.${fraction}` : ""}%`;
}
