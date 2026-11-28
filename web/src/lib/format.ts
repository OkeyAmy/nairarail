export class ApiError extends Error {
  code: string;
  status?: number;
  detail?: unknown;

  constructor(code: string, message: string, status?: number, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.status = status;
    this.detail = detail;
  }
}

export function fail(code: string, message: string, status?: number, detail?: unknown): ApiError {
  return new ApiError(code, message, status, detail);
}

function groupDigits(text: string): string {
  return text.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

export function formatAmount(
  value: number | bigint | string | null | undefined,
  decimals: number,
  minFrac: number,
  maxFrac: number,
): string {
  let amount = 0n;
  try {
    amount = BigInt(value ?? 0);
  } catch {
    amount = 0n;
  }
  const negative = amount < 0n;
  if (negative) amount = -amount;
  const text = amount.toString().padStart(decimals + 1, "0");
  const whole = text.slice(0, text.length - decimals) || "0";
  let frac = decimals === 0 ? "" : text.slice(text.length - decimals).slice(0, maxFrac);
  frac = frac.replace(/0+$/, "");
  while (frac.length < minFrac) frac += "0";
  return `${negative ? "-" : ""}${groupDigits(whole)}${frac ? `.${frac}` : ""}`;
}

export function formatUsdc(value: number | bigint | string | null | undefined): string {
  return `${formatAmount(value, 6, 2, 6)} USDC`;
}

export function formatUsdcPlain(value: number | bigint | string | null | undefined): string {
  return formatAmount(value, 6, 0, 6).replace(/,/g, "");
}

export function formatNaira(value: number | bigint | string | null | undefined): string {
  return `\u20a6${formatAmount(value, 6, 2, 2)}`;
}

export function formatCngn(value: number | bigint | string | null | undefined): string {
  return `${formatAmount(value, 6, 2, 2)} cNGN`;
}

export function formatRateNaira(micro: number | bigint | string | null | undefined): string {
  return `\u20a6${formatAmount(micro, 6, 0, 2)}`;
}

export function afterSpread(micro: number | bigint, bps: number): bigint {
  const keep = 10000n - BigInt(Number(bps) || 0);
  return (BigInt(micro || 0) * keep) / 10000n;
}

export function formatSpreadPct(bps: number | null | undefined): string {
  const percent = (Number(bps) || 0) / 100;
  const text = Number.isInteger(percent)
    ? String(percent)
    : percent.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
  return `${text}%`;
}

export function shortAddr(value: string | null | undefined, size = 4): string {
  const text = String(value ?? "");
  if (text.length <= size * 2 + 1) return text;
  return `${text.slice(0, size)}\u2026${text.slice(-size)}`;
}

export function parseUsdc(raw: string): number {
  const cleaned = String(raw || "").replace(/[,\s]/g, "");
  const match = /^(\d{1,12})(?:\.(\d{1,6}))?$/.exec(cleaned);
  if (!match) {
    throw fail("VALIDATION", "Enter an amount in USDC, like 5 or 5.25.");
  }
  const frac = (match[2] || "").padEnd(6, "0");
  const base = BigInt(match[1]) * 1_000_000n + BigInt(frac);
  if (base <= 0n) {
    throw fail("VALIDATION", "Enter an amount greater than zero.");
  }
  if (base > 9007199254740991n) {
    throw fail("VALIDATION", "That amount is too large.");
  }
  return Number(base);
}

export function parseOptionalUsdc(raw: string): number {
  const cleaned = String(raw || "").replace(/[,\s]/g, "");
  if (!cleaned || /^0+(?:\.0+)?$/.test(cleaned)) return 0;
  return parseUsdc(cleaned);
}

export function parseRateMicro(raw: string): number {
  const cleaned = String(raw || "").replace(/[,\s]/g, "");
  if (!cleaned) return 0;
  const match = /^(\d{1,7})(?:\.(\d{1,6}))?$/.exec(cleaned);
  if (!match) {
    throw fail("VALIDATION", "Enter a minimum rate in NGN per USDC, like 1450 or 1450.50.");
  }
  const frac = (match[2] || "").padEnd(6, "0");
  const micro = BigInt(match[1]) * 1_000_000n + BigInt(frac);
  if (micro > 9007199254740991n) {
    throw fail("VALIDATION", "That rate is too large.");
  }
  return Number(micro);
}

export function dateToEpoch(raw: string): number | null {
  const value = String(raw || "").trim();
  if (!value) return null;
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) {
    throw fail("VALIDATION", "Enter a valid rule expiry.");
  }
  return Math.floor(parsed / 1000);
}

export function expiryMs(value: number | string | null | undefined): number {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value < 1e12 ? value * 1000 : value;
  }
  const num = Number(value);
  if (Number.isFinite(num) && num > 0) {
    return num < 1e12 ? num * 1000 : num;
  }
  const parsed = Date.parse(String(value || ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

export function secondsLeft(value: number | string | null | undefined): number {
  const deadline = expiryMs(value);
  if (!deadline) return 0;
  return Math.max(0, Math.floor((deadline - Date.now()) / 1000));
}

export function formatClock(value: number | string | null | undefined): string {
  if (!value) return "unknown";
  const ms = expiryMs(value);
  if (!ms) return String(value);
  return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function formatDay(value: string | number | null | undefined): string {
  if (!value) return "";
  const ms = expiryMs(value);
  if (!ms) return String(value);
  return new Date(ms).toLocaleDateString([], { month: "short", day: "numeric" });
}

export function formatDateTime(value: string | number | null | undefined): string {
  if (!value) return "—";
  const ms = expiryMs(value);
  if (!ms) return String(value);
  return new Date(ms).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function base58Encode(bytes: Uint8Array | number[]): string {
  const alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
  const input = Array.from(bytes || []);
  let zeros = 0;
  while (zeros < input.length && input[zeros] === 0) zeros += 1;
  const digits: number[] = [];
  for (let i = zeros; i < input.length; i += 1) {
    let carry = input[i];
    for (let d = 0; d < digits.length; d += 1) {
      carry += digits[d] << 8;
      digits[d] = carry % 58;
      carry = (carry / 58) | 0;
    }
    while (carry > 0) {
      digits.push(carry % 58);
      carry = (carry / 58) | 0;
    }
  }
  let encoded = "1".repeat(zeros);
  for (let p = digits.length - 1; p >= 0; p -= 1) {
    encoded += alphabet[digits[p]];
  }
  return encoded;
}

export function base64ToBytes(text: string): Uint8Array {
  const binary = atob(String(text || "").replace(/\s+/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function explorerTxUrl(txid: string): string {
  return `https://explorer.solana.com/tx/${encodeURIComponent(txid)}?cluster=devnet`;
}

export function errorBannerText(err: unknown): { code: string; message: string; suffix: string } {
  const e = err as { code?: string; message?: string };
  const code = e?.code || "ERROR";
  const message = e?.message || "The request failed.";
  const suffix = code === "UNKNOWN_OUTCOME" ? "Do not retry." : "No money moved.";
  return { code, message, suffix };
}
