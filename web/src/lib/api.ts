import { ApiError, fail } from "./format";

export type AppConfig = {
  ok?: boolean;
  cluster: string;
  rpc: string;
  dev_mode: boolean;
  usdc_mint: string;
  cngn_mint: string;
  desk: string;
  max_payout_usdc: number;
  weekly_cap_usdc: number;
  quote_ttl_seconds: number;
  version: string;
};

export type PublicRate = {
  ok: boolean;
  rate_micro: number;
  rate_out_micro: number;
  source: string;
  at: number | null;
  at_iso?: string | null;
  stale: boolean;
  spread_bps: number;
  expires_at: number | null;
  desk: string;
};

export type Balances = {
  usdc: number;
  cngn: number;
};

export type Payee = {
  id: string;
  name: string;
  wallet: string;
  allowlisted: boolean;
  created_at: string;
};

export type Quote = {
  id: string;
  payer: string;
  payee_id: string;
  amount_in_usdc: number;
  rate_micro: number;
  rate_out_micro: number | null;
  amount_out_cngn: number;
  min_out_cngn: number;
  fee_usdc: number;
  spread_bps: number;
  expires_at: number;
  desk: string;
  status: string;
  created_at?: string | null;
};

export type Payout = {
  id: string;
  quote_id: string;
  payer: string;
  payee_id: string;
  amount_in_usdc: number;
  amount_out_cngn: number;
  status: string;
  txid: string | null;
  receipt_id: string | null;
  error_code: string | null;
  created_at: string;
  updated_at: string;
};

export type ReceiptLeg = {
  asset?: string;
  mint?: string;
  from?: string;
  to?: string;
  amount?: number | string;
  decimals?: number;
  [k: string]: unknown;
};

export type Receipt = {
  id: string;
  payout_id: string;
  txid: string;
  memo_hash: string;
  memo: string;
  legs: ReceiptLeg[];
  slot: number;
  verified: boolean;
  created_at?: string | null;
};

export type PublicReceipt = Receipt & {
  payer?: string | null;
  recipient?: string | null;
  payee_name?: string | null;
  amount_in_usdc?: number | null;
  amount_out_cngn?: number | null;
  rate?: number | null;
  rate_micro?: number | null;
  rate_source?: string | null;
  fee_usdc?: number | null;
  spread_bps?: number | null;
  min_out_cngn?: number | null;
  payout_status?: string | null;
  desk?: string | null;
};

export type PayoutResponse = {
  payout: Payout;
  unsigned_tx: string | null;
  receipt: Receipt | null;
};

export type PayoutTxResponse = {
  payout: Payout;
  unsigned_tx: string | null;
};

export type VaultStatus = {
  ok: boolean;
  configured: boolean;
  cluster?: string | null;
  mandate?: string | null;
  owner?: string | null;
  vault_token?: string | null;
  agent_mode?: string | null;
};

export type VaultPayResult = {
  ok: boolean;
  action: string;
  code: string;
  message: string;
  txid?: string | null;
  data?: {
    amount_usdc?: string;
    amount_out_cngn?: number;
    receipt_id?: string;
    payout_id?: string;
    slot?: number;
    mode?: string;
  };
};

export type BatchResponse = {
  batch_id: string;
  payouts: Payout[];
  unsigned_txs: (string | null)[];
};

export type Rule = {
  id: string;
  payer: string;
  per_payout_cap_usdc: number;
  weekly_cap_usdc: number;
  min_rate_micro: number;
  approval_threshold_usdc: number;
  payee_allowlist: string[];
  expires_at: number | null;
  version: number;
  signature: string | null;
  created_at?: string | null;
  active: boolean;
};

export type RuleInput = {
  per_payout_cap_usdc: number;
  weekly_cap_usdc: number;
  min_rate_micro: number;
  approval_threshold_usdc: number;
  payee_allowlist: string[];
  expires_at: number | null;
};

export type ChatAction = {
  type: "quote" | "pay" | "set_rules" | "pause" | "resume";
  payee_id?: string;
  amount_usdc?: string;
  per_payout_cap_usdc?: string;
  weekly_cap_usdc?: string;
  min_rate_micro?: number;
  approval_threshold_usdc?: number;
  expires_at?: number | string | null;
};

export type ChatTurn = {
  role: "user" | "assistant";
  content: string;
  action: ChatAction | null;
  model?: string | null;
  errorCode?: string | null;
  created_at?: string;
};

export type PublicMetrics = {
  payouts_total?: number;
  payouts_settled?: number;
  settled_volume_usdc?: number;
  payees_total?: number;
  receipts_total?: number;
  [k: string]: unknown;
};

export type LinkStatus = {
  linked: boolean;
  wallet: string | null;
  expired: boolean;
  used: boolean;
};

export type Session = {
  token: string;
  payer: string;
  walletName: string;
};

const SESSION_KEYS = {
  token: "nr.token",
  payer: "nr.payer",
  walletName: "nr.walletName",
} as const;

let authExpiredListener: ((err: ApiError) => void) | null = null;

export function onAuthExpired(fn: ((err: ApiError) => void) | null) {
  authExpiredListener = fn;
}

export function readSession(): Session {
  try {
    return {
      token: sessionStorage.getItem(SESSION_KEYS.token) || "",
      payer: sessionStorage.getItem(SESSION_KEYS.payer) || "",
      walletName: sessionStorage.getItem(SESSION_KEYS.walletName) || "",
    };
  } catch {
    return { token: "", payer: "", walletName: "" };
  }
}

export function writeSession(session: Session) {
  try {
    sessionStorage.setItem(SESSION_KEYS.token, session.token);
    sessionStorage.setItem(SESSION_KEYS.payer, session.payer);
    sessionStorage.setItem(SESSION_KEYS.walletName, session.walletName);
  } catch {
    // Memory-only fallback still works.
  }
}

export function clearStoredSession() {
  try {
    sessionStorage.removeItem(SESSION_KEYS.token);
    sessionStorage.removeItem(SESSION_KEYS.payer);
    sessionStorage.removeItem(SESSION_KEYS.walletName);
  } catch {
    // Nothing to clear.
  }
}

type RequestOptions = {
  noAuth?: boolean;
  timeoutMs?: number;
  token?: string;
};

export async function apiRequest<T>(
  method: string,
  path: string,
  body?: unknown,
  opts: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  const activeToken = opts.token ?? readSession().token;
  if (activeToken && !opts.noAuth) {
    headers.Authorization = `Bearer ${activeToken}`;
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? 25000);
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      cache: "no-store",
      credentials: "same-origin",
    });
  } catch {
    clearTimeout(timer);
    throw fail("NETWORK_ERROR", "The API could not be reached.");
  }
  clearTimeout(timer);

  const text = await response.text();
  let data: Record<string, unknown> | null = null;
  if (text) {
    try {
      data = JSON.parse(text) as Record<string, unknown>;
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    const code = (typeof data?.code === "string" && data.code) || `HTTP_${response.status}`;
    const detail = typeof data?.detail === "string" ? data.detail : "";
    const message =
      (typeof data?.message === "string" && data.message) ||
      (typeof data?.reply === "string" && data.reply) ||
      detail ||
      `The request failed (${response.status}).`;
    const err = fail(code, message, response.status, data?.detail ?? data);
    const isAuthFailure = response.status === 401 || (response.status === 403 && code === "AUTH");
    if (isAuthFailure && activeToken && !opts.noAuth) {
      clearStoredSession();
      authExpiredListener?.(fail("AUTH", "Your session expired. Sign in again."));
    }
    throw err;
  }

  if (data === null) {
    throw fail("CHAIN_ERROR", "The API returned an unreadable response.");
  }
  return data as unknown as T;
}

// ------------------------------------------------------------------ Endpoints

export async function getAppConfig(): Promise<AppConfig> {
  try {
    return await apiRequest<AppConfig>("GET", "/app/config.json", undefined, {
      noAuth: true,
      timeoutMs: 8000,
    });
  } catch {
    const raw = await apiRequest<Record<string, unknown>>("GET", "/v1/config", undefined, {
      noAuth: true,
      timeoutMs: 8000,
    });
    // Never let /v1/config leak a fallback rate into the UI.
    delete raw.rate_micro;
    delete raw.rate_fallback_micro;
    delete raw.spread_bps;
    return {
      cluster: String(raw.cluster ?? "devnet"),
      rpc: String(raw.rpc ?? "https://api.devnet.solana.com"),
      dev_mode: Boolean(raw.dev_mode),
      usdc_mint: String(raw.usdc_mint ?? ""),
      cngn_mint: String(raw.cngn_mint ?? ""),
      desk: String(raw.desk ?? ""),
      max_payout_usdc: Number(raw.platform_max_payout_usdc ?? raw.max_payout_usdc ?? 0),
      weekly_cap_usdc: Number(raw.platform_weekly_cap_usdc ?? raw.weekly_cap_usdc ?? 0),
      quote_ttl_seconds: Number(raw.quote_ttl_seconds ?? 45),
      version: String(raw.version ?? "0.1.0"),
    };
  }
}

export async function getPublicRate(): Promise<PublicRate> {
  const res = await apiRequest<PublicRate | { rate: PublicRate }>("GET", "/v1/rate", undefined, {
    noAuth: true,
    timeoutMs: 8000,
  });
  return "rate" in res && res.rate ? res.rate : (res as PublicRate);
}

export async function getPublicMetrics(): Promise<PublicMetrics> {
  return apiRequest<PublicMetrics>("GET", "/v1/public/metrics", undefined, {
    noAuth: true,
    timeoutMs: 6000,
  });
}

export async function getPublicReceipt(id: string): Promise<{ ok: boolean; receipt: PublicReceipt; verify_url: string }> {
  return apiRequest("GET", `/v1/public/receipts/${encodeURIComponent(id)}`, undefined, {
    noAuth: true,
    timeoutMs: 10000,
  });
}

export async function requestAuthNonce(wallet: string): Promise<{ nonce: string; message: string; expires_at: number }> {
  return apiRequest("POST", "/v1/auth/nonce", { wallet }, { noAuth: true });
}

export async function verifyAuthNonce(
  wallet: string,
  signature: string,
  nonce: string,
): Promise<{ token: string; payer: string }> {
  return apiRequest("POST", "/v1/auth/verify", { wallet, signature, nonce }, { noAuth: true });
}

export async function getBalances(wallet?: string): Promise<Balances> {
  const qs = wallet ? `?wallet=${encodeURIComponent(wallet)}` : "";
  return apiRequest("GET", `/v1/balances${qs}`);
}

export async function listPayees(): Promise<Payee[]> {
  return apiRequest("GET", "/v1/payees");
}

export async function createPayee(input: { name: string; wallet: string; allowlisted?: boolean }): Promise<Payee> {
  return apiRequest("POST", "/v1/payees", {
    name: input.name,
    wallet: input.wallet,
    allowlisted: input.allowlisted ?? true,
  });
}

export async function createQuote(payee_id: string, amount_in_usdc: number): Promise<Quote> {
  return apiRequest("POST", "/v1/quotes", { payee_id, amount_in_usdc });
}

export async function createPayout(quote_id: string): Promise<PayoutResponse> {
  return apiRequest("POST", "/v1/payouts", { quote_id });
}

export async function createBatchPayout(quote_ids: string[]): Promise<BatchResponse> {
  return apiRequest("POST", "/v1/payouts/batch", { quote_ids });
}

export async function submitPayout(payout_id: string, signed_tx: string): Promise<PayoutResponse> {
  return apiRequest("POST", `/v1/payouts/${encodeURIComponent(payout_id)}/submit`, { signed_tx });
}

export async function listPayouts(limit = 50): Promise<Payout[]> {
  return apiRequest("GET", `/v1/payouts?limit=${limit}`);
}

export async function getPayout(payout_id: string): Promise<Payout> {
  return apiRequest("GET", `/v1/payouts/${encodeURIComponent(payout_id)}`);
}

export async function getPayoutTransaction(payout_id: string): Promise<PayoutTxResponse> {
  return apiRequest("GET", `/v1/payouts/${encodeURIComponent(payout_id)}/transaction`);
}

export async function getVault(): Promise<VaultStatus> {
  return apiRequest("GET", "/v1/vault");
}

export async function payFromVault(
  payee_id: string,
  amount_usdc: number,
): Promise<VaultPayResult> {
  return apiRequest("POST", "/v1/vault/pay", { payee_id, amount_usdc });
}

export async function listRules(): Promise<Rule[]> {
  return apiRequest("GET", "/v1/rules");
}

export async function createRule(rule: RuleInput): Promise<Rule> {
  return apiRequest("POST", "/v1/rules", rule);
}

export async function pauseRule(): Promise<Rule> {
  return apiRequest("POST", "/v1/rules/pause");
}

export async function resumeRule(): Promise<Rule> {
  return apiRequest("POST", "/v1/rules/resume");
}

export async function sendChat(
  message: string,
  conversation_id?: string,
): Promise<{
  ok: boolean;
  conversation_id: string;
  reply: string;
  action: ChatAction | null;
  model: string | null;
}> {
  return apiRequest("POST", "/v1/chat", {
    message,
    ...(conversation_id ? { conversation_id } : {}),
  });
}

export async function getLinkStatus(code: string): Promise<LinkStatus> {
  return apiRequest("GET", `/v1/link/status?code=${encodeURIComponent(code)}`, undefined, {
    noAuth: true,
  });
}

export async function verifyLink(payload: {
  code: string;
  wallet: string;
  message: string;
  signature: string;
}): Promise<{ ok: boolean; wallet: string; telegram_user_id: number; linked_at: number }> {
  return apiRequest("POST", "/v1/link/verify", payload, { noAuth: true });
}
