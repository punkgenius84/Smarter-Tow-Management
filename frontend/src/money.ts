/**
 * Format an integer amount of minor units (cents for USD) without floating-point math.
 * The decimal string is built with integer string operations, and Intl formats the string
 * as-is (Intl.NumberFormat accepts exact decimal strings), so no binary rounding can occur.
 */
export function formatMoney(minor: number, currency: string, locale = "en-US"): string {
  if (!Number.isSafeInteger(minor)) throw new RangeError("Money must be a safe integer of minor units.");
  const formatter = new Intl.NumberFormat(locale, { style: "currency", currency });
  const digits = formatter.resolvedOptions().maximumFractionDigits ?? 2;
  const negative = minor < 0;
  const raw = String(Math.abs(minor)).padStart(digits + 1, "0");
  const whole = raw.slice(0, raw.length - digits) || "0";
  const fraction = digits ? `.${raw.slice(raw.length - digits)}` : "";
  return formatter.format(`${negative ? "-" : ""}${whole}${fraction}` as unknown as number);
}
