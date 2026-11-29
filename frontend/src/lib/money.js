// Money typed by people (P4.1 manual-test fix, owner 29 Nov): Indian-format commas are accepted ("15,000",
// "1,67,000", "2,07,682.36"). Commas are removed before checking and before sending; anything else that is not a
// plain amount (letters, a minus sign, more than 2 decimals, "₹", spaces inside) is refused with a clear message.

export const MONEY_HINT = "Enter an amount in rupees, e.g. 15,000 or 2,07,682.36.";

/** { value: "207682.36" | null, problem: text | null }. value is the clean string to send; empty input -> both null. */
export function parseMoney(text) {
  const raw = String(text ?? "").trim();
  if (!raw) return { value: null, problem: null };
  const clean = raw.replace(/,/g, "");
  if (!/^\d+(\.\d{1,2})?$/.test(clean) || /^,|,$|,,|,\./.test(raw)) return { value: null, problem: MONEY_HINT };
  return { value: clean, problem: null };
}

/** The clean value, or null when the text is empty or not an amount. */
export function moneyValue(text) {
  return parseMoney(text).value;
}
