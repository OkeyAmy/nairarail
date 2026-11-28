/* NairaRail payer app — vanilla JS, hash routing, no build step.
 *
 * Sign-in is proof of wallet ownership: the wallet signs the nonce message and
 * the API issues a short-lived bearer token kept in sessionStorage. Every
 * protected /v1 call carries Authorization: Bearer; the public rate and auth
 * challenge calls deliberately do not. The browser never holds a server key:
 * payout signing happens in Phantom/Solflare and the desk co-signs the same
 * transaction.
 */
(function () {
  "use strict";

  var WEB3_CDN = "https://unpkg.com/@solana/web3.js@1.99.0/lib/index.iife.min.js";
  var DEVNET_GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG";
  var STALE_MS = 5 * 60 * 1000;
  var EXPLORER = "https://explorer.solana.com/tx/";
  var CNGN_URL = "https://www.cngn.co";

  var state = {
    token: "",
    wallet: "",
    walletName: "",
    provider: null,
    config: null,
    network: "unknown",
    quote: null,
    quotePayeeName: "",
    draft: { payeeId: "", amountText: "" },
    balances: null,
    rateError: null,
    payees: [],
    payouts: [],
    rules: [],
    rulePrompt: null,
    ruleSaved: null,
    chat: {
      messages: [],
      conversationId: "",
      seq: 0,
      draft: "",
      busy: false,
      payeesLoaded: false
    },
    pending: null,
    failure: null,
    result: null,
    sending: false,
    authError: null,
    signingIn: false,
    timers: [],
    tokenSeq: 0
  };

  // --------------------------------------------------------------- utilities
  function fail(code, message) {
    var error = new Error(message);
    error.code = code;
    return error;
  }

  function h(tag, props) {
    var node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (key) {
        var value = props[key];
        if (value === null || value === undefined || value === false) {
          return;
        }
        if (key === "class") {
          node.className = value;
        } else if (key === "text") {
          node.textContent = String(value);
        } else if (key === "dataset") {
          Object.keys(value).forEach(function (name) {
            node.dataset[name] = String(value[name]);
          });
        } else if (key === "on") {
          Object.keys(value).forEach(function (eventName) {
            node.addEventListener(eventName, value[eventName]);
          });
        } else if (value === true) {
          node.setAttribute(key, "");
        } else {
          node.setAttribute(key, String(value));
        }
      });
    }
    for (var index = 2; index < arguments.length; index += 1) {
      append(node, arguments[index]);
    }
    return node;
  }

  function append(node, child) {
    if (child === null || child === undefined || child === false) {
      return;
    }
    if (Array.isArray(child)) {
      child.forEach(function (item) { append(node, item); });
      return;
    }
    if (child instanceof Node) {
      node.appendChild(child);
      return;
    }
    node.appendChild(document.createTextNode(String(child)));
  }

  function clear(node) {
    if (node) {
      node.textContent = "";
    }
  }

  function group(text) {
    return String(text).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function formatAmount(value, decimals, minFrac, maxFrac) {
    var amount;
    try {
      amount = BigInt(value === null || value === undefined ? 0 : value);
    } catch (_) {
      amount = BigInt(0);
    }
    var negative = amount < BigInt(0);
    if (negative) {
      amount = -amount;
    }
    var text = amount.toString().padStart(decimals + 1, "0");
    var whole = text.slice(0, text.length - decimals) || "0";
    var frac = decimals === 0 ? "" : text.slice(text.length - decimals).slice(0, maxFrac);
    frac = frac.replace(/0+$/, "");
    while (frac.length < minFrac) {
      frac += "0";
    }
    return (negative ? "-" : "") + group(whole) + (frac ? "." + frac : "");
  }

  function usdc(value) {
    return formatAmount(value, 6, 2, 6) + " USDC";
  }

  function naira(value) {
    return "\u20a6" + formatAmount(value, 6, 2, 2);
  }

  function rateNaira(micro) {
    return "\u20a6" + formatAmount(micro, 6, 0, 2);
  }

  function afterSpread(micro, bps) {
    var keep = BigInt(10000) - BigInt(Number(bps) || 0);
    return (BigInt(micro || 0) * keep) / BigInt(10000);
  }

  function short(value, size) {
    var text = String(value || "");
    var keep = size || 4;
    if (text.length <= keep * 2 + 1) {
      return text;
    }
    return text.slice(0, keep) + "\u2026" + text.slice(-keep);
  }

  function parseUsdc(raw) {
    var cleaned = String(raw || "").replace(/[,\s]/g, "");
    var match = /^(\d{1,12})(?:\.(\d{1,6}))?$/.exec(cleaned);
    if (!match) {
      throw fail("VALIDATION", "Enter an amount in USDC, like 5 or 5.25.");
    }
    var frac = (match[2] || "").padEnd(6, "0");
    var base = BigInt(match[1]) * BigInt(1000000) + BigInt(frac);
    if (base <= BigInt(0)) {
      throw fail("VALIDATION", "Enter an amount greater than zero.");
    }
    if (base > BigInt("9007199254740991")) {
      throw fail("VALIDATION", "That amount is too large.");
    }
    return Number(base);
  }

  function parseOptionalUsdc(raw) {
    var cleaned = String(raw || "").replace(/[,\s]/g, "");
    if (!cleaned) {
      return 0;
    }
    if (/^0+(?:\.0+)?$/.test(cleaned)) {
      return 0;
    }
    return parseUsdc(cleaned);
  }

  function parseRateMicro(raw) {
    var cleaned = String(raw || "").replace(/[,\s]/g, "");
    if (!cleaned) {
      return 0;
    }
    var match = /^(\d{1,7})(?:\.(\d{1,6}))?$/.exec(cleaned);
    if (!match) {
      throw fail("VALIDATION", "Enter a minimum rate in NGN per USDC, like 1450 or 1450.50.");
    }
    var frac = (match[2] || "").padEnd(6, "0");
    var micro = BigInt(match[1]) * BigInt(1000000) + BigInt(frac);
    if (micro > BigInt("9007199254740991")) {
      throw fail("VALIDATION", "That rate is too large.");
    }
    return Number(micro);
  }

  function dateToEpoch(raw) {
    var value = String(raw || "").trim();
    if (!value) {
      return null;
    }
    var parsed = Date.parse(value);
    if (!isFinite(parsed)) {
      throw fail("VALIDATION", "Enter a valid rule expiry.");
    }
    return Math.floor(parsed / 1000);
  }

  function base64ToBytes(text) {
    var binary = atob(String(text || "").replace(/\s+/g, ""));
    var bytes = new Uint8Array(binary.length);
    for (var index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return bytes;
  }

  function bytesToBase64(bytes) {
    var binary = "";
    var chunk = 0x8000;
    for (var index = 0; index < bytes.length; index += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunk));
    }
    return btoa(binary);
  }

  function expiryMs(value) {
    if (typeof value === "number" && isFinite(value)) {
      return value < 1e12 ? value * 1000 : value;
    }
    var number = Number(value);
    if (isFinite(number) && number > 0) {
      return number < 1e12 ? number * 1000 : number;
    }
    var parsed = Date.parse(String(value || ""));
    return isFinite(parsed) ? parsed : 0;
  }

  function secondsLeft(value) {
    var deadline = expiryMs(value);
    if (!deadline) {
      return 0;
    }
    return Math.max(0, Math.floor((deadline - Date.now()) / 1000));
  }

  function duration(seconds) {
    if (seconds >= 86400) {
      return Math.floor(seconds / 86400) + "d";
    }
    if (seconds >= 3600) {
      return Math.floor(seconds / 3600) + "h";
    }
    if (seconds >= 60) {
      return Math.floor(seconds / 60) + "m";
    }
    return seconds + "s";
  }

  function isStale(iso) {
    if (!iso) {
      return true;
    }
    var at = Date.parse(String(iso));
    if (!isFinite(at)) {
      return true;
    }
    return Date.now() - at > STALE_MS;
  }

  function clock(iso) {
    if (!iso) {
      return "unknown";
    }
    var at = Date.parse(String(iso));
    if (!isFinite(at)) {
      return String(iso);
    }
    return new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function day(iso) {
    if (!iso) {
      return "";
    }
    var at = Date.parse(String(iso));
    if (!isFinite(at)) {
      return String(iso);
    }
    return new Date(at).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function pct(bps) {
    var percent = (Number(bps) || 0) / 100;
    var text = Number.isInteger(percent)
      ? String(percent)
      : percent.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
    return text + "%";
  }

  function clearTimers() {
    state.timers.forEach(function (timer) { clearInterval(timer); });
    state.timers = [];
  }

  function hasSession() {
    return Boolean(state.token && state.wallet);
  }

  function readStoredSession() {
    try {
      return {
        token: sessionStorage.getItem("nr.token") || "",
        payer: sessionStorage.getItem("nr.payer") || "",
        name: sessionStorage.getItem("nr.walletName") || ""
      };
    } catch (_) {
      return { token: "", payer: "", name: "" };
    }
  }

  function persistSession(token, payer, name) {
    try {
      sessionStorage.setItem("nr.token", token);
      sessionStorage.setItem("nr.payer", payer);
      sessionStorage.setItem("nr.walletName", name || "");
    } catch (_) {
      // Memory-only session is still valid for this page.
    }
  }

  function clearSession(reason) {
    state.token = "";
    state.wallet = "";
    state.walletName = "";
    state.provider = null;
    state.network = "unknown";
    state.quote = null;
    state.pending = null;
    state.failure = null;
    state.result = null;
    state.rules = [];
    state.rulePrompt = null;
    state.ruleSaved = null;
    resetChat();
    state.sending = false;
    state.authError = reason || null;
    try {
      sessionStorage.removeItem("nr.token");
      sessionStorage.removeItem("nr.payer");
      sessionStorage.removeItem("nr.walletName");
    } catch (_) {
      // Nothing else to clear.
    }
    renderWalletPill();
  }

  function base58Encode(bytes) {
    var alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
    var input = Array.prototype.slice.call(bytes || []);
    var zeros = 0;
    while (zeros < input.length && input[zeros] === 0) {
      zeros += 1;
    }
    var digits = [];
    for (var index = zeros; index < input.length; index += 1) {
      var carry = input[index];
      for (var digit = 0; digit < digits.length; digit += 1) {
        carry += digits[digit] << 8;
        digits[digit] = carry % 58;
        carry = (carry / 58) | 0;
      }
      while (carry > 0) {
        digits.push(carry % 58);
        carry = (carry / 58) | 0;
      }
    }
    var encoded = "1".repeat(zeros);
    for (var position = digits.length - 1; position >= 0; position -= 1) {
      encoded += alphabet[digits[position]];
    }
    return encoded;
  }

  function errorLine(error) {
    var code = (error && error.code) || "ERROR";
    var message = (error && error.message) || "The request failed.";
    if (code === "UNKNOWN_OUTCOME") {
      return code + " \u2014 " + message + " Do not retry.";
    }
    return code + " \u2014 " + message + " No money moved.";
  }

  function routeToRules(error) {
    state.rulePrompt = error || fail("RULES_REQUIRED", "A payout rule is required first.");
    state.failure = null;
    nav("rules");
  }

  // -------------------------------------------------------------------- api
  async function api(method, path, body, options) {
    var opts = options || {};
    var headers = { Accept: "application/json" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (state.token && !opts.noAuth) {
      headers.Authorization = "Bearer " + state.token;
    }

    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, opts.timeoutMs || 25000);
    var response;
    try {
      response = await fetch(path, {
        method: method,
        headers: headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
        cache: "no-store",
        credentials: "same-origin"
      });
    } catch (cause) {
      clearTimeout(timer);
      var network = fail("NETWORK_ERROR", "The API could not be reached.");
      network.cause = cause;
      throw network;
    }
    clearTimeout(timer);

    var text = await response.text();
    var data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (_) {
        data = null;
      }
    }
    if (!response.ok) {
      var detail = data && typeof data.detail === "string" ? data.detail : "";
      var error = fail(
        (data && data.code) || "HTTP_" + response.status,
        (data && (data.message || detail)) || "The request failed (" + response.status + ")."
      );
      error.status = response.status;
      error.detail = data && data.detail;
      var authFailure = response.status === 401 || (response.status === 403 && error.code === "AUTH");
      if (authFailure && state.token && !opts.noAuth) {
        clearSession(fail("AUTH", "Your session expired. Sign in again."));
      }
      throw error;
    }
    if (data === null) {
      throw fail("CHAIN_ERROR", "The API returned an unreadable response.");
    }
    return data;
  }

  // ---------------------------------------------------------------- config
  async function loadConfig() {
    try {
      var config = await api("GET", "/app/config.json", undefined, { noAuth: true });
      state.config = config;
      return;
    } catch (_) {
      // The API still exposes the public config if the webapp route is absent.
    }
    try {
      var publicConfig = await api("GET", "/v1/config", undefined, { noAuth: true });
      publicConfig.rpc = publicConfig.rpc || "https://api.devnet.solana.com";
      publicConfig.quote_ttl_seconds = publicConfig.quote_ttl_seconds || 45;
      // Never let /v1/config carry a rate into the UI: /v1/rate is the only
      // source, and an unavailable feed must stay unavailable.
      delete publicConfig.rate_micro;
      delete publicConfig.spread_bps;
      state.config = publicConfig;
    } catch (_) {
      state.config = null;
    }
  }

  async function checkNetwork() {
    var rpc = (state.config && state.config.rpc) || "https://api.devnet.solana.com";
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, 6000);
    try {
      var response = await fetch(rpc, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "getGenesisHash" }),
        cache: "no-store",
        signal: controller.signal
      });
      if (!response.ok) {
        throw new Error("rpc status " + response.status);
      }
      var payload = await response.json();
      state.network = payload.result === DEVNET_GENESIS ? "devnet" : (payload.result ? "other" : "unavailable");
    } catch (_) {
      state.network = "unavailable";
    } finally {
      clearTimeout(timer);
    }
    renderWalletPill();
  }

  function networkLabel() {
    if (state.network === "devnet") { return "devnet"; }
    if (state.network === "other") { return "wrong network"; }
    if (state.network === "unavailable") { return "network unchecked"; }
    return "checking network";
  }

  function renderWalletPill() {
    var pill = document.querySelector("[data-wallet-pill]");
    if (!pill) {
      return;
    }
    if (!hasSession()) {
      pill.textContent = "Sign in";
      pill.dataset.network = "";
      return;
    }
    var label = short(state.wallet, 4) + " \u00b7 " + networkLabel();
    pill.textContent = label;
    pill.dataset.network = state.network;
  }

  // --------------------------------------------------------------- wallets
  function detectWallet() {
    if (window.phantom && window.phantom.solana && window.phantom.solana.isPhantom) {
      return { provider: window.phantom.solana, name: "Phantom" };
    }
    if (window.solflare && window.solflare.isSolflare) {
      return { provider: window.solflare, name: "Solflare" };
    }
    if (window.solana && window.solana.isPhantom) {
      return { provider: window.solana, name: "Phantom" };
    }
    if (window.backpack) {
      return { provider: window.backpack, name: "Backpack" };
    }
    if (window.solana && typeof window.solana.connect === "function") {
      return { provider: window.solana, name: "Solana wallet" };
    }
    return null;
  }

  function watchWallet(found) {
    try {
      if (!found.provider.on) {
        return;
      }
      found.provider.on("accountChanged", function (next) {
        var address = next && next.toString ? next.toString() : "";
        if (!address || address !== state.wallet) {
          clearSession(fail("AUTH", "The wallet account changed. Sign in again."));
          renderWalletPill();
          renderApp();
        }
      });
      found.provider.on("disconnect", function () {
        clearSession(fail("AUTH", "The wallet disconnected. Sign in again."));
        state.network = "unknown";
        renderWalletPill();
        renderApp();
      });
    } catch (_) {
      // Older wallet APIs do not expose events; Sign out still works.
    }
  }

  async function signIn() {
    if (state.signingIn) {
      return;
    }
    state.authError = null;
    state.signingIn = true;
    renderApp();
    try {
      var found = detectWallet();
      if (!found) {
        throw fail("WALLET_NOT_FOUND", "No Solana wallet found. Install Phantom or Solflare.");
      }
      if (typeof found.provider.signMessage !== "function") {
        throw fail("WALLET_NO_SIGN_MESSAGE", "This wallet cannot sign the login message.");
      }
      var response = await found.provider.connect();
      var publicKey = (response && response.publicKey) || found.provider.publicKey;
      var address = publicKey && publicKey.toString ? publicKey.toString() : String(publicKey || "");
      if (!address) {
        throw fail("WALLET_NOT_CONNECTED", "The wallet did not return an address.");
      }

      var challenge = await api("POST", "/v1/auth/nonce", { wallet: address }, { noAuth: true });
      if (!challenge || !challenge.message || !challenge.nonce) {
        throw fail("AUTH", "The API did not return a sign-in challenge.");
      }
      var signed;
      try {
        signed = await found.provider.signMessage(
          new TextEncoder().encode(challenge.message),
          "utf8"
        );
      } catch (cause) {
        var text = String((cause && cause.message) || cause || "");
        if (cause && cause.code === 4001 || /reject|denied|cancel/i.test(text)) {
          throw fail("WALLET_REJECTED", "The wallet rejected the sign-in message.");
        }
        throw fail("AUTH", "The wallet did not sign the login message.");
      }
      var signatureBytes = signed && signed.signature ? signed.signature : signed;
      if (!signatureBytes || typeof signatureBytes.length !== "number") {
        throw fail("AUTH", "The wallet did not return a signature.");
      }
      var verified = await api(
        "POST",
        "/v1/auth/verify",
        {
          wallet: address,
          signature: base58Encode(signatureBytes),
          nonce: challenge.nonce
        },
        { noAuth: true }
      );
      if (!verified || !verified.token) {
        throw fail("AUTH", "The API did not issue a session.");
      }
      state.provider = found.provider;
      state.token = verified.token;
      state.wallet = verified.payer || address;
      state.walletName = found.name;
      state.authError = null;
      persistSession(state.token, state.wallet, state.walletName);
      watchWallet(found);
      await checkNetwork();
    } catch (error) {
      state.authError = error && error.code
        ? error
        : fail("AUTH", "Sign-in did not complete.");
      state.token = "";
      state.wallet = "";
      state.walletName = "";
      state.provider = null;
      try {
        sessionStorage.removeItem("nr.token");
        sessionStorage.removeItem("nr.payer");
        sessionStorage.removeItem("nr.walletName");
      } catch (_) {
        // Nothing to clear.
      }
    } finally {
      state.signingIn = false;
      renderWalletPill();
      renderApp();
    }
  }

  async function signOut() {
    var found = state.provider || detectWallet();
    clearSession(null);
    if (found && found.provider && found.provider.disconnect) {
      try { await found.provider.disconnect(); } catch (_) { /* best effort */ }
    } else if (found && found.disconnect) {
      try { await found.disconnect(); } catch (_) { /* best effort */ }
    }
    renderApp();
  }

  var web3Promise = null;
  function loadWeb3() {
    if (window.solanaWeb3) {
      return Promise.resolve(window.solanaWeb3);
    }
    if (web3Promise) {
      return web3Promise;
    }
    web3Promise = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = WEB3_CDN;
      script.async = true;
      script.crossOrigin = "anonymous";
      // Pinned version plus SRI: a changed CDN payload will not execute.
      script.integrity = "sha384-DjHoHg45N+L5RZPO5p+uK874TyHExfoonwFDUKKpozAERZGg+SY8y+ntxvWd672b";
      script.onload = function () {
        if (window.solanaWeb3) {
          resolve(window.solanaWeb3);
        } else {
          reject(fail("WALLET_LIB", "The Solana library loaded without its expected API."));
        }
      };
      script.onerror = function () {
        reject(fail("WALLET_LIB", "The Solana library could not be loaded from the CDN."));
      };
      document.head.appendChild(script);
    });
    return web3Promise;
  }

  function preflightWallet() {
    if (state.network === "other") {
      throw fail("WRONG_NETWORK", "Switch the wallet to Solana devnet, then try again.");
    }
    var found = detectWallet();
    if (!found) {
      throw fail("WALLET_NOT_CONNECTED", "Connect the wallet that owns this payer address.");
    }
    var live = found.provider.publicKey && found.provider.publicKey.toString
      ? found.provider.publicKey.toString()
      : "";
    if (live && state.wallet && live !== state.wallet) {
      throw fail("WALLET_MISMATCH", "The active wallet account changed. Reconnect before signing.");
    }
    return found;
  }

  async function signTransaction(unsignedTx) {
    var found = preflightWallet();
    var web3 = await loadWeb3();
    var transaction;
    try {
      transaction = web3.Transaction.from(base64ToBytes(unsignedTx));
    } catch (_) {
      throw fail("CHAIN_ERROR", "The transaction from the server could not be read.");
    }
    var signed;
    try {
      signed = await found.provider.signTransaction(transaction);
    } catch (cause) {
      var text = String((cause && cause.message) || cause || "");
      if (cause && cause.code === 4001 || /reject|denied|cancel/i.test(text)) {
        throw fail("WALLET_REJECTED", "The wallet rejected the signature.");
      }
      throw fail(
        "WALLET_PARTIAL_SIGN",
        "This wallet would not sign a transaction that still needs the desk signature." +
          (text ? " Wallet said: " + text.slice(0, 240) : "")
      );
    }
    var raw = null;
    if (signed && typeof signed.serialize === "function") {
      try {
        raw = signed.serialize({ requireAllSignatures: false, verifySignatures: false });
      } catch (_) {
        raw = null;
      }
    }
    if (!raw && signed && signed.transaction && typeof signed.transaction.serialize === "function") {
      raw = signed.transaction.serialize();
    }
    if (!raw) {
      throw fail("WALLET_PARTIAL_SIGN", "The wallet returned a transaction with no signature.");
    }
    return bytesToBase64(raw);
  }

  // ----------------------------------------------------------------- router
  function readRoute() {
    var raw = location.hash || "";
    if (raw.indexOf("#") === 0) {
      raw = raw.slice(1);
    }
    if (!raw) {
      var path = location.pathname || "";
      if (path === "/app" || path === "/app/") {
        raw = "/";
      } else if (path.indexOf("/app/") === 0) {
        raw = path.slice(4);
      }
    }
    raw = raw.split("?")[0];
    return raw.replace(/^\/+/, "").replace(/\/+$/, "");
  }

  function nav(route) {
    var target = "#/" + String(route || "").replace(/^\/+/, "");
    if (location.hash === target) {
      renderApp();
    } else {
      location.hash = target;
    }
  }

  function setActiveTab(route) {
    var root = route.split("/")[0];
    Array.prototype.forEach.call(document.querySelectorAll(".tabbar a"), function (link) {
      var tab = link.getAttribute("data-tab") || "";
      var active = tab === "" ? route === "" : root === tab;
      if (active) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });
  }

  function renderApp() {
    if (document.body.dataset.page !== "app") {
      return;
    }
    clearTimers();
    var token = ++state.tokenSeq;
    var route = readRoute();
    setActiveTab(route);
    renderWalletPill();

    if (route === "" || route === "home") { renderHome(token); return; }
    if (route === "send") { renderSend(token); return; }
    if (route === "send/quote") { renderQuote(token); return; }
    if (route === "send/sign") { renderSigning(token); return; }
    if (route === "send/done") { renderDone(token); return; }
    if (route === "send/failed") { renderFailed(token); return; }
    if (route === "activity") { renderActivity(token); return; }
    if (route.indexOf("activity/") === 0) { renderPayoutDetail(token, route.slice(9)); return; }
    if (route.indexOf("sign/") === 0) { renderSignPage(token, route.slice(5)); return; }
    if (route === "payees" || route === "payees/new") { renderPayees(token, route === "payees/new"); return; }
    if (route === "rules") { renderRules(token); return; }
    if (route === "agent") { renderAgent(token); return; }
    if (route === "settings") { renderSettings(token); return; }
    mount(h("div", { class: "stack" },
      h("div", { class: "card" },
        h("h2", { text: "Page not found" }),
        h("p", { class: "muted", text: "That screen is not part of this build." }),
        h("a", { class: "btn btn-primary", href: "#/", text: "Back to home" })
      )
    ));
  }

  function mount(node) {
    var view = document.querySelector("#view");
    if (!view) {
      return;
    }
    clear(view);
    view.removeAttribute("aria-busy");
    view.appendChild(node);
  }

  function loadingView(label) {
    return h("div", { class: "card", "aria-busy": "true" },
      h("p", { class: "muted" }, h("span", { class: "spinner" }), " " + label)
    );
  }

  function screenHead(title, right) {
    return h("div", { class: "screen-head" },
      h("h1", { text: title }),
      right || null
    );
  }

  function kvRow(label, value, opts) {
    var options = opts || {};
    var dd = h("dd", { class: options.soft ? "soft" : (options.big ? "big" : "") });
    append(dd, value);
    return h("div", null, h("dt", { text: label }), dd);
  }

  function statusPill(status) {
    var value = String(status || "unknown");
    return h("span", { class: "status status-" + value, text: value });
  }

  function errorCard(error, options) {
    var opts = options || {};
    var code = (error && error.code) || "ERROR";
    var unknown = code === "UNKNOWN_OUTCOME";
    var actions = [];
    if (opts.retry) {
      actions.push(h("button", {
        class: "btn btn-secondary",
        type: "button",
        text: "Try again",
        on: { click: opts.retry }
      }));
    }
    if (opts.actions) {
      actions = actions.concat(opts.actions);
    }
    return h("div", { class: "card card-error" },
      h("div", { class: "badges" }, h("span", { class: "badge badge-bad", text: code })),
      h("h2", { text: unknown ? "Outcome unknown" : "That did not go through" }),
      h("p", { text: (error && error.message) || "The request failed." }),
      h("p", { class: "hint-box" },
        h("strong", { text: unknown ? "Do not retry." : "No money moved." }),
        unknown
          ? " Open activity, find the transaction id, and check it before trying again."
          : " Nothing left your wallet."
      ),
      actions.length ? h("div", { class: "actions" }, actions) : null
    );
  }

  function setInlineError(node, message) {
    if (!node) {
      return;
    }
    node.textContent = message || "";
    node.hidden = !message;
  }

  // ------------------------------------------------------------------- home
  async function renderHome(token) {
    mount(loadingView("Reading your wallet\u2026"));
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }

    var results = await Promise.allSettled([
      api("GET", "/v1/balances?wallet=" + encodeURIComponent(state.wallet)),
      api("GET", "/v1/payees"),
      api("GET", "/v1/payouts?payer=" + encodeURIComponent(state.wallet) + "&limit=3"),
      fetchRate()
    ]);
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }

    var balances = results[0].status === "fulfilled" ? results[0].value : null;
    var balancesError = results[0].status === "rejected" ? results[0].reason : null;
    var payees = results[1].status === "fulfilled" && Array.isArray(results[1].value) ? results[1].value : [];
    var payouts = results[2].status === "fulfilled" && Array.isArray(results[2].value) ? results[2].value : [];
    var rate = results[3].status === "fulfilled" ? results[3].value : null;

    state.balances = balances;
    state.payees = payees;
    state.payouts = payouts;

    var stack = h("div", { class: "stack" },
      screenHead("Home", h("span", { class: "badge badge-dev", text: "devnet" })),
      walletCard(),
      buildAlerts(rate, balances),
      balanceGrid(balances, balancesError),
      buildRateCard(rate),
      h("div", { class: "actions" },
        h("a", { class: "btn btn-primary", href: "#/send", text: "Pay someone" }),
        h("a", { class: "btn btn-secondary", href: "#/agent", text: "Ask NairaRail" }),
        h("a", { class: "btn btn-ghost", href: "#/activity", text: "Activity" })
      ),
      payeesCard(payees),
      recentPayoutsCard(payouts)
    );
    mount(stack);
  }

  async function renderSignedOut(token) {
    var rate = await fetchRate();
    if (token !== state.tokenSeq) {
      return;
    }
    var wallet = detectWallet();
    var authError = state.authError;
    var children = [
      screenHead("Home", h("span", { class: "badge badge-dev", text: "devnet" })),
      h("div", { class: "card" },
        h("h2", { text: "Sign in with your wallet" }),
        h("p", { class: "muted", text: "NairaRail asks your wallet to sign a login message, then keeps a short-lived bearer token in this tab. The message is not a transaction: no fee, no money moved." }),
        authError ? h("p", { class: "alert alert-bad" },
          h("strong", { text: (authError.code || "AUTH") + " \u2014 " }),
          authError.message || "Sign-in did not complete."
        ) : null,
        h("div", { class: "actions" },
          h("button", {
            class: "btn btn-primary",
            type: "button",
            disabled: state.signingIn,
            text: state.signingIn
              ? "Waiting for signature\u2026"
              : (wallet ? "Sign in with " + wallet.name : "Sign in with wallet"),
            on: { click: signIn }
          })
        ),
        h("p", { class: "small muted", text: "The wallet holds your USDC and signs every payout. NairaRail never holds a key." }),
        h("p", { class: "small muted", text: "Devnet only. Test funds. cNGN cannot be redeemed for naira in this build." })
      ),
      buildRateCard(rate),
      h("div", { class: "card card-flat" },
        h("h2", { text: "Already paid someone?" }),
        h("p", { class: "small muted", text: "Every payout has a public receipt. Open one with its id." }),
        h("a", { class: "btn btn-ghost", href: "/#verify", text: "Open the receipt lookup" })
      )
    ];
    mount(h("div", { class: "stack" }, children));
  }

  function walletCard() {
    return h("div", { class: "card wallet-card" },
      h("div", { class: "grow" },
        h("div", { class: "small muted", text: "Payer wallet" }),
        h("div", { class: "address", text: state.wallet }),
        h("div", { class: "badges" },
          h("span", {
            class: state.network === "devnet" ? "badge badge-ok" : (state.network === "other" ? "badge badge-bad" : "badge badge-warn"),
            text: networkLabel()
          }),
          state.walletName ? h("span", { class: "badge", text: state.walletName }) : null
        )
      ),
      h("button", {
        class: "btn btn-small btn-ghost",
        type: "button",
        text: "Settings",
        on: { click: function () { nav("settings"); } }
      })
    );
  }

  function buildAlerts(rate, balances) {
    var alerts = [];
    if (state.network === "other") {
      alerts.push(h("div", { class: "alert alert-bad" }, h("strong", { text: "Wrong network. " }), "Switch the wallet to Solana devnet before signing."));
    } else if (state.network === "unavailable") {
      alerts.push(h("div", { class: "alert alert-warn" }, h("strong", { text: "Network unchecked. " }), "The RPC did not answer; signing may still work."));
    }
    if (rate && rateStatus(rate) === "stale") {
      alerts.push(h("div", { class: "alert alert-warn" }, h("strong", { text: "Rate is stale. " }), "This is the last good observation, not a fresh quote."));
    }
    if (balances && balances.usdc === 0) {
      alerts.push(h("div", { class: "alert alert-warn" }, h("strong", { text: "No USDC. " }), "Fund this devnet wallet before paying."));
    }
    return alerts.length ? h("div", { class: "stack-tight" }, alerts) : null;
  }

  function balanceGrid(balances, error) {
    if (error) {
      return errorCard(error, { retry: renderApp });
    }
    return h("div", { class: "balance-grid" },
      h("div", { class: "card balance-card" },
        h("div", { class: "label", text: "USDC" }),
        h("div", { class: "value" }, formatAmount(balances ? balances.usdc : 0, 6, 2, 2), h("span", { class: "unit", text: " USDC" }))
      ),
      h("div", { class: "card balance-card" },
        h("div", { class: "label", text: "cNGN" }),
        h("div", { class: "value" }, formatAmount(balances ? balances.cngn : 0, 6, 2, 2), h("span", { class: "unit", text: " cNGN" })),
        h("a", {
          class: "small muted",
          href: CNGN_URL,
          target: "_blank",
          rel: "noopener noreferrer",
          text: "What is cNGN?"
        })
      )
    );
  }

  function buildRateCard(rate) {
    if (!rate) {
      var error = state.rateError;
      var code = (error && error.code) || "RATE_UNAVAILABLE";
      var message = code === "RATE_UNAVAILABLE"
        ? "The public rate feed is unavailable. No rate is shown; the app will not invent one."
        : "The rate could not be loaded.";
      return h("div", { class: "card card-warn" },
        h("div", { class: "badges" }, h("span", { class: "badge badge-warn", text: code })),
        h("h2", { text: "Rate unavailable" }),
        h("p", { class: "small", text: message }),
        error ? h("p", { class: "small muted", text: error.message || "" }) : null,
        h("button", { class: "btn btn-secondary", type: "button", text: "Retry", on: { click: renderApp } })
      );
    }
    var status = rateStatus(rate);
    return h("div", { class: "card" },
      h("div", { class: "screen-head" },
        h("h2", { text: "Live rate" }),
        h("div", { class: "badges" },
          h("span", { class: status === "fresh" ? "badge badge-ok" : "badge badge-warn", text: status })
        )
      ),
      h("div", { class: "rate-line" },
        h("strong", { text: rateNaira(rate.rate_micro) }),
        h("span", { text: "per 1 USDC" })
      ),
      h("dl", { class: "kv" },
        rate.rate_out_micro && rate.rate_out_micro !== rate.rate_micro
          ? kvRow("Effective rate", rateNaira(rate.rate_out_micro) + " / USDC")
          : null,
        rate.spread_bps !== null && rate.spread_bps !== undefined
          ? kvRow("Spread", pct(rate.spread_bps))
          : null,
        kvRow("Source", rate.source || "unknown", { soft: true }),
        kvRow("Observed", rate.at_iso ? clock(rate.at_iso) : "not reported", { soft: true }),
        rate.expires_at
          ? kvRow("Valid until", clock(epochIso(rate.expires_at)), { soft: true })
          : null
      ),
      h("button", { class: "btn btn-ghost btn-small", type: "button", text: "Refresh rate", on: { click: renderApp } })
    );
  }

  function payeesCard(payees) {
    var list = payees.slice(0, 5).map(function (payee) {
      return h("li", null,
        h("div", { class: "row-link" },
          h("div", { class: "grow" },
            h("div", { class: "name", text: payee.name }),
            h("div", { class: "sub", text: short(payee.wallet, 6) })
          ),
          payee.allowlisted ? h("span", { class: "badge badge-ok", text: "allowed" }) : h("span", { class: "badge badge-warn", text: "not allowed" })
        )
      );
    });
    return h("section", { class: "card" },
      h("div", { class: "screen-head" },
        h("h2", { text: "Saved payees" }),
        h("a", { class: "btn-link", href: "#/payees", text: "All" })
      ),
      payees.length
        ? h("ul", { class: "list" }, list)
        : h("div", { class: "empty" },
          h("p", { text: "No payees yet. Add your first person." }),
          h("a", { class: "btn btn-secondary", href: "#/payees/new", text: "Add a person" })
        )
    );
  }

  function recentPayoutsCard(payouts) {
    return h("section", { class: "card" },
      h("div", { class: "screen-head" },
        h("h2", { text: "Recent payouts" }),
        h("a", { class: "btn-link", href: "#/activity", text: "All" })
      ),
      payouts.length
        ? h("ul", { class: "list" }, payouts.slice(0, 3).map(payoutRow))
        : h("div", { class: "empty", text: "No payouts yet." })
    );
  }

  function payoutRow(payout) {
    var receiptId = payout.receipt_id || "";
    var href = receiptId ? "/r/" + encodeURIComponent(receiptId) : "#/activity/" + encodeURIComponent(payout.id);
    var name = (findPayee(payout.payee_id) || {}).name || "Payout " + short(payout.id, 4);
    return h("li", null,
      h("a", { class: "row-link", href: href },
        h("div", { class: "grow" },
          h("div", { class: "name", text: name }),
          h("div", { class: "sub" }, day(payout.created_at), statusPill(payout.status))
        ),
        h("div", { class: "end" },
          h("div", { class: "amount", text: naira(payout.amount_out_cngn) })
        ),
        h("span", { class: "chev", "aria-hidden": "true", text: "\u203a" })
      )
    );
  }

  function findPayee(id) {
    for (var index = 0; index < state.payees.length; index += 1) {
      if (state.payees[index].id === id) {
        return state.payees[index];
      }
    }
    return null;
  }

  function epochIso(value) {
    if (value === null || value === undefined || value === "") {
      return null;
    }
    if (typeof value === "number" || /^\d+$/.test(String(value))) {
      var number = Number(value);
      return new Date(number < 1e12 ? number * 1000 : number).toISOString();
    }
    return String(value);
  }

  function normalizeRate(payload) {
    var body = payload && payload.rate ? payload.rate : payload;
    if (!body || !body.rate_micro) {
      return null;
    }
    return {
      rate_micro: body.rate_micro,
      rate_out_micro: body.rate_out_micro || null,
      spread_bps: body.spread_bps === undefined ? null : body.spread_bps,
      source: body.source || "unknown",
      at_iso: epochIso(body.at_iso || body.at || body.updated_at),
      expires_at: body.expires_at || null,
      desk: body.desk || null,
      stale: Boolean(body.stale)
    };
  }

  function rateStatus(rate) {
    if (!rate) {
      return "unavailable";
    }
    if (rate.stale) {
      return "stale";
    }
    if (rate.expires_at && secondsLeft(rate.expires_at) <= 0) {
      return "stale";
    }
    if (rate.at_iso && isStale(rate.at_iso)) {
      return "stale";
    }
    return "fresh";
  }

  async function fetchRate() {
    state.rateError = null;
    try {
      var payload = await api("GET", "/v1/rate", undefined, { noAuth: true, timeoutMs: 8000 });
      var rate = normalizeRate(payload);
      if (!rate) {
        throw fail("RATE_UNAVAILABLE", "The rate feed returned no rate.");
      }
      return rate;
    } catch (error) {
      state.rateError = error;
      return null;
    }
  }

  // ------------------------------------------------------------------- send
  async function renderSend(token) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading payees\u2026"));
    var results = await Promise.allSettled([
      api("GET", "/v1/payees"),
      api("GET", "/v1/balances?wallet=" + encodeURIComponent(state.wallet))
    ]);
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    var payees = results[0].status === "fulfilled" && Array.isArray(results[0].value) ? results[0].value : [];
    var balances = results[1].status === "fulfilled" ? results[1].value : null;
    var payeesError = results[0].status === "rejected" ? results[0].reason : null;
    state.payees = payees;
    state.balances = balances;

    if (state.draft.payeeId && !findPayee(state.draft.payeeId)) {
      state.draft.payeeId = "";
    }

    var stack = h("div", { class: "stack" },
      screenHead("Send", h("span", { class: "badge badge-dev", text: "devnet" })),
      state.network === "other" ? h("div", { class: "alert alert-bad" }, h("strong", { text: "Wrong network. " }), "Quotes work, but signing will be blocked until you switch to devnet.") : null,
      payeesError ? errorCard(payeesError, { retry: renderApp }) : null,
      sendForm(payees, balances),
      payeeAddCard(payees.length === 0)
    );
    mount(stack);
  }

  function sendForm(payees, balances) {
    var select = h("select", { name: "payee", required: true });
    select.appendChild(h("option", { value: "", text: "Choose a person\u2026" }));
    payees.forEach(function (payee) {
      select.appendChild(h("option", {
        value: payee.id,
        text: payee.name + " \u2014 " + short(payee.wallet, 4)
      }));
    });
    if (state.draft.payeeId) {
      select.value = state.draft.payeeId;
    }

    var amount = h("input", {
      name: "amount",
      inputmode: "decimal",
      autocomplete: "off",
      spellcheck: "false",
      placeholder: "5.00",
      required: true,
      value: state.draft.amountText || ""
    });

    var formError = h("p", { class: "form-error", hidden: true });
    var submit = h("button", { class: "btn btn-primary btn-wide", type: "submit", text: "Get quote" });
    var cap = state.config && state.config.max_payout_usdc
      ? "Platform maximum per payout: " + usdc(state.config.max_payout_usdc) +
        ". Your saved rule can be lower."
      : "";

    select.addEventListener("change", function () {
      state.draft.payeeId = select.value;
    });
    amount.addEventListener("input", function () {
      state.draft.amountText = amount.value;
    });

    var form = h("form", { class: "stack", novalidate: true },
      h("div", { class: "card" },
        h("div", { class: "screen-head" },
          h("h2", { text: "Amount" }),
          h("span", { class: "small muted", text: balances ? "Available " + usdc(balances.usdc) : "Balance unavailable" })
        ),
        h("label", { class: "field" },
          h("span", { text: "You send (USDC)" }),
          amount,
          h("p", { class: "hint", text: "The firm rate, fee and minimum out are shown on the next screen." })
        ),
        h("div", { class: "actions" },
          h("button", {
            class: "btn btn-ghost btn-small",
            type: "button",
            text: "Use max",
            on: {
              click: function () {
                if (balances) {
                  amount.value = formatAmount(balances.usdc, 6, 0, 6);
                  state.draft.amountText = amount.value;
                }
              }
            }
          })
        ),
        cap ? h("p", { class: "hint", text: cap }) : null,
        h("p", { class: "hint" }, h("a", { href: "#/rules", text: "Set your payout rules" }))
      ),
      h("div", { class: "card" },
        h("h2", { text: "Payee" }),
        h("label", { class: "field" },
          h("span", { text: "Who receives the naira?" }),
          select,
          h("p", { class: "hint" }, "Not listed? ", h("a", { href: "#/payees/new", text: "Add a person" }), " first.")
        )
      ),
      formError,
      submit
    );

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      setInlineError(formError, "");
      var payeeId = select.value;
      if (!payeeId) {
        setInlineError(formError, "VALIDATION \u2014 Choose a payee. No money moved.");
        return;
      }
      var amountBase;
      try {
        amountBase = parseUsdc(amount.value);
      } catch (error) {
        setInlineError(formError, errorLine(error));
        return;
      }
      submit.disabled = true;
      submit.textContent = "Quoting\u2026";
      try {
        var quote = await api("POST", "/v1/quotes", {
          payee_id: payeeId,
          amount_in_usdc: amountBase
        });
        state.quote = quote;
        state.quotePayeeName = (findPayee(payeeId) || {}).name || "";
        state.draft = { payeeId: payeeId, amountText: amount.value };
        nav("send/quote");
      } catch (error) {
        if (error.code === "RULES_REQUIRED") {
          routeToRules(error);
          return;
        }
        if (!hasSession()) {
          renderApp();
          return;
        }
        setInlineError(formError, errorLine(error));
      } finally {
        submit.disabled = false;
        submit.textContent = "Get quote";
      }
    });

    return form;
  }

  function payeeAddCard(open) {
    var details = h("details", { class: "card" });
    if (open) {
      details.setAttribute("open", "");
    }
    details.appendChild(h("summary", { text: "Add a payee" }));

    var name = h("input", { name: "name", autocomplete: "off", placeholder: "Ada", required: true });
    var wallet = h("input", { name: "wallet", autocomplete: "off", spellcheck: "false", placeholder: "Solana wallet address", required: true });
    var formError = h("p", { class: "form-error", hidden: true });
    var submit = h("button", { class: "btn btn-secondary", type: "submit", text: "Save payee" });

    var form = h("form", { class: "stack", novalidate: true },
      h("div", { class: "form-row" },
        h("label", { class: "field" }, h("span", { text: "Name" }), name),
        h("label", { class: "field" }, h("span", { text: "Wallet" }), wallet)
      ),
      formError,
      submit
    );

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      setInlineError(formError, "");
      var nameValue = name.value.trim();
      var walletValue = wallet.value.trim();
      if (!nameValue) {
        setInlineError(formError, "VALIDATION \u2014 A name is required.");
        return;
      }
      if (!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(walletValue)) {
        setInlineError(formError, "VALIDATION \u2014 That does not look like a Solana address.");
        return;
      }
      submit.disabled = true;
      try {
        var payee = await api("POST", "/v1/payees", { name: nameValue, wallet: walletValue });
        state.draft.payeeId = payee.id;
        state.chat.payeesLoaded = false;
        toast("Payee saved.");
        nav("send");
      } catch (error) {
        if (!hasSession()) {
          renderApp();
          return;
        }
        var extra = error.detail && error.detail.payee_id ? " That wallet is already saved." : "";
        setInlineError(formError, errorLine(error) + extra);
      } finally {
        submit.disabled = false;
      }
    });

    details.appendChild(form);
    return details;
  }

  // ------------------------------------------------------------------ quote
  function renderQuote(token) {
    if (!hasSession()) {
      renderSignedOut(token);
      return;
    }
    if (!state.quote) {
      mount(h("div", { class: "stack" },
        h("div", { class: "card" },
          h("h2", { text: "No live quote" }),
          h("p", { class: "muted", text: "Quotes last seconds. Start again from send." }),
          h("a", { class: "btn btn-primary", href: "#/send", text: "Back to send" })
        )
      ));
      return;
    }
    var quote = state.quote;
    var left = secondsLeft(quote.expires_at);
    var expired = left <= 0;
    var paused = !!(state.config && state.config.paused);
    var name = state.quotePayeeName || (findPayee(quote.payee_id) || {}).name || "Payee " + short(quote.payee_id, 5);
    var effectiveRate = BigInt(quote.rate_out_micro || afterSpread(quote.rate_micro, quote.spread_bps));

    var countdown = h("span", {
      class: "countdown",
      dataset: { tone: expired ? "expired" : (left <= 10 ? "urgent" : "") },
      text: expired ? "expired" : "in " + duration(left)
    });

    var walletButton = h("button", {
      class: "btn btn-primary btn-wide",
      type: "button",
      text: "Sign and pay with wallet",
      disabled: expired
    });
    walletButton.addEventListener("click", payWithWallet);

    var refresh = h("button", {
      class: "btn btn-ghost",
      type: "button",
      text: "Refresh quote",
      on: { click: refreshQuote }
    });

    var stack = h("div", { class: "stack" },
      screenHead("Review payout", h("span", { class: "badge badge-dev", text: "devnet" })),
      expired ? h("div", { class: "card card-warn" },
        h("h2", { text: "Rate expired" }),
        h("p", { text: "No money moved. Request a fresh quote to continue." }),
        refresh
      ) : null,
      paused ? h("div", { class: "alert alert-warn", text: "The desk is paused. A new quote will fail until it resumes." }) : null,
      h("div", { class: "card" },
        h("p", { class: "small muted", text: "To " + name }),
        h("div", { class: "quote-out" },
          h("div", { class: "label", text: "They receive" }),
          h("div", { class: "value", text: naira(quote.amount_out_cngn) }),
          h("div", { class: "sub", text: "minimum " + naira(quote.min_out_cngn) })
        ),
        h("dl", { class: "kv" },
          kvRow("You send", usdc(quote.amount_in_usdc), { big: true }),
          kvRow("Rate", rateNaira(quote.rate_micro) + " / USDC"),
          effectiveRate === BigInt(quote.rate_micro)
            ? null
            : kvRow("Effective rate", rateNaira(effectiveRate) + " / USDC"),
          kvRow("Spread", pct(quote.spread_bps)),
          kvRow("Fee (shown, included)", usdc(quote.fee_usdc)),
          kvRow("Minimum received", naira(quote.min_out_cngn)),
          kvRow("Expires", countdown),
          kvRow("Desk", short(quote.desk, 4), { soft: true })
        )
      ),
      h("div", { class: "card stack-tight" },
        walletButton,
        h("p", { class: "hint-box" },
          "Wallet signing is partial by design: your wallet signs, then the desk co-signs the same transaction. ",
          "If the wallet refuses a transaction with an empty desk signature slot, the payout is not submitted and no money moves. Try a wallet that supports partial signing."
        ),
        h("div", { class: "actions" }, refresh, h("button", {
          class: "btn btn-ghost",
          type: "button",
          text: "Cancel",
          on: { click: function () { state.quote = null; nav("send"); } }
        }))
      )
    );

    mount(stack);

    if (!expired) {
      var tick = setInterval(function () {
        var seconds = secondsLeft(quote.expires_at);
        if (seconds <= 0) {
          clearInterval(tick);
          countdown.textContent = "expired";
          countdown.dataset.tone = "expired";
          walletButton.disabled = true;
          renderApp();
        } else {
          countdown.textContent = "in " + duration(seconds);
          countdown.dataset.tone = seconds <= 10 ? "urgent" : "";
        }
      }, 500);
      state.timers.push(tick);
    }
  }

  async function refreshQuote() {
    var quote = state.quote;
    if (!quote) {
      nav("send");
      return;
    }
    try {
      var fresh = await api("POST", "/v1/quotes", {
        payee_id: quote.payee_id,
        amount_in_usdc: quote.amount_in_usdc
      });
      state.quote = fresh;
      state.failure = null;
      renderApp();
    } catch (error) {
      if (error.code === "RULES_REQUIRED") {
        routeToRules(error);
        return;
      }
      state.failure = error;
      nav("send/failed");
    }
  }

  async function payWithWallet() {
    var quote = state.quote;
    if (!quote || secondsLeft(quote.expires_at) <= 0) {
      renderApp();
      return;
    }
    state.failure = null;
    state.result = null;
    state.pending = null;
    state.sending = true;
    nav("send/sign");
    try {
      // Check the wallet before creating the payout: a mismatch must not burn
      // the quote or leave a built transaction behind.
      preflightWallet();
      var created = await api("POST", "/v1/payouts", { quote_id: quote.id });
      var payout = created.payout;
      if (!payout) {
        throw fail("CHAIN_ERROR", "The server did not return a payout.");
      }
      if (payout.status === "held") {
        state.result = created;
        state.quote = null;
        nav("send/done");
        return;
      }
      if (!created.unsigned_tx) {
        throw fail("CHAIN_ERROR", "The server did not return a transaction to sign.");
      }
      state.pending = { payout: payout, unsignedTx: created.unsigned_tx, quote: quote };
      var signed = await signTransaction(created.unsigned_tx);
      var result = await api("POST", "/v1/payouts/" + encodeURIComponent(payout.id) + "/submit", {
        signed_tx: signed
      });
      state.result = result;
      state.pending = null;
      state.quote = null;
      nav("send/done");
    } catch (error) {
      if (error.code === "RULES_REQUIRED") {
        routeToRules(error);
        return;
      }
      state.failure = error;
      nav("send/failed");
    } finally {
      state.sending = false;
    }
  }

  async function retryPending() {
    if (!state.pending) {
      nav("send");
      return;
    }
    state.failure = null;
    state.sending = true;
    nav("send/sign");
    try {
      var signed = await signTransaction(state.pending.unsignedTx);
      var result = await api(
        "POST",
        "/v1/payouts/" + encodeURIComponent(state.pending.payout.id) + "/submit",
        { signed_tx: signed }
      );
      state.result = result;
      state.pending = null;
      state.quote = null;
      nav("send/done");
    } catch (error) {
      if (error.code === "RULES_REQUIRED") {
        routeToRules(error);
        return;
      }
      state.failure = error;
      nav("send/failed");
    } finally {
      state.sending = false;
    }
  }

  // ------------------------------------------------------------------- sign
  function renderSigning(token) {
    if (!hasSession()) {
      renderSignedOut(token);
      return;
    }
    if (!state.sending) {
      mount(h("div", { class: "stack" },
        h("div", { class: "card" },
          h("h2", { text: "Nothing is in progress" }),
          h("p", { class: "muted", text: "Start a payout to build and sign a transaction." }),
          h("a", { class: "btn btn-primary", href: "#/send", text: "Send a payout" })
        )
      ));
      return;
    }
    var hint = h("p", {
      class: "small muted",
      text: "Approve the transaction in your wallet. The desk co-signs after you sign. Do not close this tab."
    });
    var stack = h("div", { class: "stack" },
      h("div", { class: "card card-ok" },
        h("h2", null, h("span", { class: "spinner" }), " Waiting for your wallet\u2026"),
        hint,
        h("p", { class: "small muted", text: "No fake progress: the transaction id appears only after the chain answers." })
      )
    );
    mount(stack);

    var started = Date.now();
    var timer = setInterval(function () {
      if (Date.now() - started > 25000 && hint.textContent.indexOf("Still waiting") < 0) {
        hint.textContent = "Still waiting. Check the wallet window, or go back and start a fresh quote.";
      }
    }, 1000);
    state.timers.push(timer);
  }

  // ------------------------------------------------------------------- done
  function renderDone(token) {
    if (!hasSession()) {
      renderSignedOut(token);
      return;
    }
    var result = state.result;
    if (!result) {
      mount(h("div", { class: "stack" },
        h("div", { class: "card" },
          h("h2", { text: "No payout to show" }),
          h("p", { class: "muted", text: "Open activity to see every payout and its receipt." }),
          h("a", { class: "btn btn-primary", href: "#/activity", text: "Activity" })
        )
      ));
      return;
    }
    var payout = result.payout || {};
    var receipt = result.receipt || null;
    var receiptId = (receipt && receipt.id) || payout.receipt_id || "";
    var held = payout.status === "held";
    var payeeName = (findPayee(payout.payee_id) || {}).name || state.quotePayeeName || "the recipient";

    var receiptCard = null;
    if (receipt) {
      receiptCard = h("div", { class: "card" },
        h("h2", { text: "Receipt" }),
        h("dl", { class: "kv" },
          kvRow("Paid out", naira(receipt.amount_out_cngn || payout.amount_out_cngn), { big: true }),
          kvRow("Transaction", short(receipt.txid, 6), { soft: true }),
          kvRow("Slot", String(receipt.slot || "\u2014"), { soft: true }),
          kvRow("Memo hash", short(receipt.memo_hash, 8), { soft: true }),
          kvRow("Verified", receipt.verified ? "yes" : "mismatch", { soft: true })
        ),
        h("p", { class: "small muted", text: "The public page recomputes the memo hash and reads both token legs. No account needed." })
      );
    }

    var actions = [
      h("a", { class: receiptId ? "btn btn-secondary" : "btn btn-primary", href: "#/send", text: "Send another" }),
      h("a", { class: "btn btn-ghost", href: "#/activity", text: "Activity" })
    ];
    if (receiptId) {
      actions.unshift(h("a", {
        class: "btn btn-primary",
        href: "/r/" + encodeURIComponent(receiptId),
        text: "View receipt"
      }));
    }

    var txid = payout.txid || (receipt && receipt.txid) || "";
    var cluster = state.config && state.config.cluster === "devnet" ? "?cluster=devnet" : "";
    mount(h("div", { class: "stack" },
      h("div", { class: held ? "card card-warn" : "card card-ok" },
        h("div", { class: "badges" }, statusPill(payout.status || "unknown")),
        h("h1", { text: held ? "Held for approval" : "Payout settled" }),
        h("p", { class: "hero-amount", text: naira(payout.amount_out_cngn) }),
        h("p", { class: "muted", text: held
          ? "No money moved. This payout is above an approval threshold."
          : "Sent to " + payeeName + " on Solana devnet." }),
        txid ? h("p", { class: "small" },
          h("a", {
            href: EXPLORER + encodeURIComponent(txid) + cluster,
            target: "_blank",
            rel: "noopener noreferrer",
            text: "Open transaction on the explorer"
          })
        ) : null,
        h("div", { class: "actions" }, actions)
      ),
      receiptCard,
      h("p", { class: "small muted center", text: "Devnet receipt. Test funds, not real money." })
    ));
  }

  function renderFailed(token) {
    if (!hasSession()) {
      renderSignedOut(token);
      return;
    }
    var error = state.failure || fail("CHAIN_ERROR", "The payout did not complete.");
    var actions = [];
    if (state.pending) {
      actions.push(h("button", {
        class: "btn btn-secondary",
        type: "button",
        text: "Try signing again",
        on: { click: retryPending }
      }));
    }
    actions.push(h("a", { class: "btn btn-ghost", href: "#/activity", text: "Activity" }));

    var explanation = null;
    if (error.code === "WALLET_PARTIAL_SIGN" || error.code === "WALLET_UNSUPPORTED") {
      explanation = h("div", { class: "alert alert-warn" },
        h("strong", { text: "Why this happened. " }),
        "This wallet will not sign a transaction that still has an empty signature slot for the desk. Nothing was submitted. Try a wallet that supports partial signing."
      );
    } else if (error.code === "WRONG_NETWORK") {
      explanation = h("div", { class: "alert alert-warn" },
        h("strong", { text: "Wrong network. " }),
        "Switch the wallet to Solana devnet, then start a fresh quote."
      );
    } else if (error.code === "QUOTE_EXPIRED") {
      explanation = h("div", { class: "alert alert-warn" },
        h("strong", { text: "The rate expired. " }),
        "Nothing was signed and no money moved. Request a fresh quote."
      );
    }

    mount(h("div", { class: "stack" },
      screenHead("Not completed", statusPill("failed")),
      errorCard(error, { actions: actions }),
      explanation,
      h("button", {
        class: "btn btn-primary btn-wide",
        type: "button",
        text: "Start over",
        on: {
          click: function () {
            state.quote = null;
            state.pending = null;
            state.failure = null;
            state.result = null;
            state.sending = false;
            nav("send");
          }
        }
      })
    ));
  }

  // --------------------------------------------------------------- activity
  async function renderActivity(token) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading payouts\u2026"));
    var results = await Promise.allSettled([
      api("GET", "/v1/payouts?payer=" + encodeURIComponent(state.wallet) + "&limit=100"),
      api("GET", "/v1/payees")
    ]);
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    if (results[0].status === "rejected") {
      mount(h("div", { class: "stack" },
        screenHead("Activity"),
        errorCard(results[0].reason, { retry: renderApp })
      ));
      return;
    }
    var payouts = Array.isArray(results[0].value) ? results[0].value : [];
    state.payouts = payouts;
    if (results[1].status === "fulfilled" && Array.isArray(results[1].value)) {
      state.payees = results[1].value;
    }

    var filter = h("select", { name: "status" });
    ["all", "settled", "held", "failed", "built", "unknown"].forEach(function (value) {
      filter.appendChild(h("option", { value: value, text: value }));
    });

    var list = h("ul", { class: "list" });
    function paint() {
      clear(list);
      var shown = payouts.filter(function (payout) {
        return filter.value === "all" || payout.status === filter.value;
      });
      if (!shown.length) {
        list.appendChild(h("li", null, h("div", { class: "empty", text: "No payouts match." })));
        return;
      }
      shown.forEach(function (payout) {
        list.appendChild(payoutRow(payout));
      });
    }
    filter.addEventListener("change", paint);
    paint();

    mount(h("div", { class: "stack" },
      screenHead("Activity", h("span", { class: "badge badge-dev", text: payouts.length + " total" })),
      h("div", { class: "card" },
        h("label", { class: "field" }, h("span", { text: "Filter" }), filter)
      ),
      h("div", { class: "card" }, payouts.length ? list : h("div", { class: "empty", text: "No payouts yet. Send the first one." }))
    ));
  }

  // ------------------------------------------------------------------- sign
  async function renderSignPage(token, payoutId) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading the transaction\u2026"));
    var loaded = null;
    var loadError = null;
    try {
      loaded = await api(
        "GET",
        "/v1/payouts/" + encodeURIComponent(payoutId) + "/transaction"
      );
    } catch (error) {
      loadError = error;
    }
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    if (loadError) {
      var retryHref = "#/activity/" + encodeURIComponent(payoutId);
      var hint =
        loadError.code === "NOT_FOUND"
          ? "This payout belongs to a different wallet. Sign in with the wallet that built it, then open the link again."
          : "Nothing is waiting to be signed for this payout.";
      mount(h("div", { class: "stack" },
        screenHead("Sign payout"),
        h("div", { class: "card" },
          h("h2", { text: hint }),
          h("p", { class: "small muted", text: (loadError.code || "ERROR") + " \u00b7 " + (loadError.message || "") })
        ),
        h("div", { class: "card" },
          h("p", { class: "small muted", text: "Signed in as " + (state.wallet || "unknown wallet") })
        ),
        h("a", { class: "btn btn-ghost", href: retryHref, text: "Open payout" })
      ));
      return;
    }

    try {
      var payees = await api("GET", "/v1/payees");
      if (Array.isArray(payees)) {
        state.payees = payees;
      }
    } catch (_) {
      // The page still works without the payee's display name.
    }

    var payout = loaded.payout || {};
    var unsignedTx = loaded.unsigned_tx || "";
    var statusNode = h("p", { class: "small muted" });
    var button = h("button", {
      class: "btn btn-primary btn-wide",
      type: "button",
      text: "Sign & send"
    });

    button.addEventListener("click", async function () {
      if (!unsignedTx) {
        return;
      }
      button.disabled = true;
      button.textContent = "Waiting for your wallet\u2026";
      statusNode.textContent = "Approve the transaction in your wallet. It costs a network fee.";
      try {
        var signed = await signTransaction(unsignedTx);
        button.textContent = "Submitting\u2026";
        var result = await api(
          "POST",
          "/v1/payouts/" + encodeURIComponent(payout.id || payoutId) + "/submit",
          { signed_tx: signed }
        );
        var receipt = (result && result.receipt) || null;
        if (receipt && receipt.id) {
          window.location.href = "/r/" + encodeURIComponent(receipt.id);
          return;
        }
        var settled = (result && result.payout) || {};
        if (settled.id) {
          nav("activity/" + encodeURIComponent(settled.id));
          return;
        }
        nav("activity");
      } catch (error) {
        button.disabled = false;
        button.textContent = "Sign & send";
        statusNode.textContent =
          ((error && error.code) || "ERROR") + " \u00b7 " +
          ((error && error.message) || "The payout was not submitted.");
      }
    });

    mount(h("div", { class: "stack" },
      screenHead("Sign payout", statusPill(payout.status || "built")),
      h("div", { class: "card" },
        h("dl", { class: "kv" },
          kvRow("Out", naira(payout.amount_out_cngn || 0), { big: true }),
          kvRow("In", usdc(payout.amount_in_usdc || 0)),
          kvRow("Payee", (findPayee(payout.payee_id) || {}).name || short(payout.payee_id || "", 6), { soft: true }),
          kvRow("Payout", payout.id || payoutId, { soft: true })
        ),
        h("p", { class: "small" },
          "Telegram built this payout but cannot sign it. This page asks your wallet to approve exactly this transaction."
        ),
        button,
        statusNode
      ),
      h("a", { class: "btn btn-ghost", href: "#/activity", text: "Not now" })
    ));
  }

  async function renderPayoutDetail(token, payoutId) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading payout\u2026"));
    try {
      var payout = await api("GET", "/v1/payouts/" + encodeURIComponent(payoutId));
      if (token !== state.tokenSeq) {
        return;
      }
      if (!hasSession()) {
        await renderSignedOut(token);
        return;
      }
      var receiptLink = payout.receipt_id
        ? h("a", { class: "btn btn-primary", href: "/r/" + encodeURIComponent(payout.receipt_id), text: "View receipt" })
        : h("p", { class: "small muted", text: "No receipt yet. A receipt exists only after the chain settles both legs." });
      mount(h("div", { class: "stack" },
        screenHead("Payout", statusPill(payout.status)),
        h("div", { class: "card" },
          h("dl", { class: "kv" },
            kvRow("Out", naira(payout.amount_out_cngn), { big: true }),
            kvRow("In", usdc(payout.amount_in_usdc)),
            kvRow("Status", payout.status),
            kvRow("Payee", (findPayee(payout.payee_id) || {}).name || short(payout.payee_id, 6), { soft: true }),
            kvRow("Transaction", payout.txid ? short(payout.txid, 6) : "none", { soft: true }),
            kvRow("Error code", payout.error_code || "none", { soft: true }),
            kvRow("Created", clock(payout.created_at), { soft: true })
          ),
          receiptLink,
          payout.txid ? h("p", { class: "small" }, h("a", {
            href: EXPLORER + encodeURIComponent(payout.txid) + "?cluster=devnet",
            target: "_blank",
            rel: "noopener noreferrer",
            text: "Open on the explorer"
          })) : null
        ),
        h("a", { class: "btn btn-ghost", href: "#/activity", text: "Back to activity" })
      ));
    } catch (error) {
      if (token !== state.tokenSeq) {
        return;
      }
      mount(h("div", { class: "stack" },
        screenHead("Payout"),
        errorCard(error, { actions: [h("a", { class: "btn btn-ghost", href: "#/activity", text: "Back to activity" })] })
      ));
    }
  }

  // ----------------------------------------------------------------- payees
  async function renderPayees(token, openNew) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading payees\u2026"));
    try {
      var payees = await api("GET", "/v1/payees");
      if (token !== state.tokenSeq) {
        return;
      }
      if (!hasSession()) {
        await renderSignedOut(token);
        return;
      }
      state.payees = Array.isArray(payees) ? payees : [];
      var rows = state.payees.map(function (payee) {
        return h("li", null,
          h("div", { class: "row-link" },
            h("div", { class: "grow" },
              h("div", { class: "name", text: payee.name }),
              h("div", { class: "sub", text: payee.wallet })
            ),
            payee.allowlisted ? h("span", { class: "badge badge-ok", text: "allowed" }) : h("span", { class: "badge badge-warn", text: "blocked" })
          )
        );
      });
      mount(h("div", { class: "stack" },
        screenHead("Payees", h("a", { class: "btn btn-small btn-secondary", href: "#/payees/new", text: "Add person" })),
        h("div", { class: "card" },
          state.payees.length
            ? h("ul", { class: "list" }, rows)
            : h("div", { class: "empty", text: "No saved payees yet." })
        ),
        (openNew || state.payees.length === 0) ? payeeAddCard(true) : h("p", { class: "small muted", text: "Payees are stored by the API and are only visible to this payer wallet." })
      ));
    } catch (error) {
      if (token !== state.tokenSeq) {
        return;
      }
      mount(h("div", { class: "stack" },
        screenHead("Payees"),
        errorCard(error, { retry: renderApp })
      ));
    }
  }

  // ------------------------------------------------------------------ rules
  function ruleFacts(rule) {
    var allowed = (rule.payee_allowlist || []).map(function (id) {
      return (findPayee(id) || {}).name || short(id, 4);
    }).join(", ") || "no payee restriction";
    return h("dl", { class: "kv" },
      kvRow("Per payout", usdc(rule.per_payout_cap_usdc)),
      kvRow("Per week", usdc(rule.weekly_cap_usdc)),
      kvRow("Minimum rate", rule.min_rate_micro ? rateNaira(rule.min_rate_micro) + " / USDC" : "none", { soft: !rule.min_rate_micro }),
      kvRow("Ask above", rule.approval_threshold_usdc ? usdc(rule.approval_threshold_usdc) : "never", { soft: !rule.approval_threshold_usdc }),
      kvRow("Allowed payees", allowed, { soft: true }),
      kvRow("Expires", rule.expires_at ? new Date(rule.expires_at * 1000).toLocaleString() : "never", { soft: true })
    );
  }

  function ruleCard(rule) {
    return h("div", { class: "card" },
      h("div", { class: "screen-head" },
        h("h2", { text: "Your rule v" + rule.version }),
        h("span", { class: rule.active ? "badge badge-ok" : "badge", text: rule.active ? "active" : "inactive" })
      ),
      ruleFacts(rule)
    );
  }

  function ruleForm(payees) {
    var perPayout = h("input", {
      name: "per_payout",
      inputmode: "decimal",
      autocomplete: "off",
      placeholder: "Your per-payout limit",
      required: true
    });
    var weekly = h("input", {
      name: "weekly",
      inputmode: "decimal",
      autocomplete: "off",
      placeholder: "Your weekly limit",
      required: true
    });
    var minRate = h("input", {
      name: "min_rate",
      inputmode: "decimal",
      autocomplete: "off",
      placeholder: "Optional, e.g. 1450"
    });
    var approval = h("input", {
      name: "approval",
      inputmode: "decimal",
      autocomplete: "off",
      placeholder: "Optional; ask me above this"
    });
    var expiry = h("input", {
      name: "expiry",
      type: "datetime-local"
    });

    var allowList = h("div", { class: "stack-tight" });
    if (payees.length) {
      payees.forEach(function (payee) {
        var box = h("input", { type: "checkbox", "data-payee-id": payee.id });
        allowList.appendChild(h("label", { class: "check-row" },
          box,
          h("span", { text: payee.name + " — " + short(payee.wallet, 4) })
        ));
      });
    } else {
      allowList.appendChild(h("p", { class: "small muted", text: "No saved payees yet. Leaving this empty means no payee restriction." }));
    }

    var platform = state.config
      ? "Platform maximum: " + usdc(state.config.max_payout_usdc) + " per payout and " +
        usdc(state.config.weekly_cap_usdc) + " per week. This is a service ceiling, not your rule."
      : "The platform also enforces a service ceiling. Your rule is the lower of the two.";

    var formError = h("p", { class: "form-error", hidden: true });
    var submit = h("button", { class: "btn btn-primary btn-wide", type: "submit", text: "Save rule" });

    var form = h("form", { class: "stack", novalidate: true },
      h("div", { class: "form-row" },
        h("label", { class: "field" },
          h("span", { text: "Per-payout cap (USDC)" }),
          perPayout
        ),
        h("label", { class: "field" },
          h("span", { text: "Weekly cap (USDC)" }),
          weekly
        )
      ),
      h("div", { class: "form-row" },
        h("label", { class: "field" },
          h("span", { text: "Minimum rate (NGN per USDC)" }),
          minRate,
          h("p", { class: "hint", text: "Leave empty if any rate is acceptable." })
        ),
        h("label", { class: "field" },
          h("span", { text: "Ask me above (USDC)" }),
          approval,
          h("p", { class: "hint", text: "Payouts above this threshold are held for approval." })
        )
      ),
      h("label", { class: "field" },
        h("span", { text: "Expires (optional)" }),
        expiry
      ),
      h("div", { class: "field" },
        h("span", { text: "Payee allowlist" }),
        allowList,
        h("p", { class: "hint", text: "Select the people this rule may pay. None selected means no payee restriction." })
      ),
      h("p", { class: "hint-box", text: platform }),
      formError,
      submit
    );

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      setInlineError(formError, "");
      submit.disabled = true;
      submit.textContent = "Saving rule…";
      try {
        var perBase = parseUsdc(perPayout.value);
        var weeklyBase = parseUsdc(weekly.value);
        if (perBase > weeklyBase) {
          throw fail("VALIDATION", "The per-payout cap cannot exceed the weekly cap.");
        }
        var approvalBase = parseOptionalUsdc(approval.value);
        var minRateMicro = parseRateMicro(minRate.value);
        var expiresAt = dateToEpoch(expiry.value);
        var allowlist = Array.prototype.slice
          .call(allowList.querySelectorAll("input[type=checkbox]:checked"))
          .map(function (box) { return box.dataset.payeeId; });

        var body = {
          per_payout_cap_usdc: perBase,
          weekly_cap_usdc: weeklyBase,
          min_rate_micro: minRateMicro,
          approval_threshold_usdc: approvalBase,
          payee_allowlist: allowlist
        };
        if (expiresAt !== null) {
          body.expires_at = expiresAt;
        }
        var rule = await api("POST", "/v1/rules", body);
        state.ruleSaved = rule;
        state.rulePrompt = null;
        state.rules = [rule].concat(state.rules.filter(function (item) {
          return item.id !== rule.id;
        }));
        toast("Rule saved.");
        renderApp();
      } catch (error) {
        var extra = error.code === "RULES_REQUIRED"
          ? " The API still needs a rule before it will quote or pay."
          : "";
        setInlineError(formError, errorLine(error) + extra);
      } finally {
        submit.disabled = false;
        submit.textContent = "Save rule";
      }
    });

    return form;
  }

  async function renderRules(token) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(loadingView("Loading rules…"));
    var results = await Promise.allSettled([
      api("GET", "/v1/rules"),
      api("GET", "/v1/payees")
    ]);
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    if (results[0].status === "rejected") {
      mount(h("div", { class: "stack" },
        screenHead("Rules"),
        errorCard(results[0].reason, { retry: renderApp })
      ));
      return;
    }
    var rules = Array.isArray(results[0].value) ? results[0].value : [];
    var payees = results[1].status === "fulfilled" && Array.isArray(results[1].value)
      ? results[1].value
      : [];
    state.rules = rules;
    state.payees = payees;
    var saved = state.ruleSaved;
    state.ruleSaved = null;

    var prompt = state.rulePrompt;
    var cards = rules.map(ruleCard);
    var platform = state.config
      ? h("div", { class: "card card-flat" },
        h("h3", { text: "Platform maximum" }),
        h("p", { class: "small muted", text: "A service ceiling, not your rule. Your rule can be lower; the API uses the lower value." }),
        h("dl", { class: "kv" },
          kvRow("Per payout ceiling", usdc(state.config.max_payout_usdc)),
          kvRow("Weekly ceiling", usdc(state.config.weekly_cap_usdc))
        )
      )
      : null;

    mount(h("div", { class: "stack" },
      screenHead("Rules", h("a", { class: "btn btn-small btn-ghost", href: "#/settings", text: "Settings" })),
      prompt ? h("div", { class: "alert alert-warn" },
        h("strong", { text: (prompt.code || "RULES_REQUIRED") + ". " }),
        prompt.message || "A payout rule is required before quoting or paying."
      ) : null,
      h("p", { class: "small muted", text: "These are your limits. Set them yourself; the platform maximum is only a ceiling." }),
      saved ? h("div", { class: "card card-ok" },
        h("h2", { text: "Rule saved" }),
        h("p", { class: "small", text: "The API returned this rule." }),
        ruleFacts(saved)
      ) : null,
      cards.length ? cards : h("div", { class: "card" },
        h("h2", { text: "No rule yet" }),
        h("p", { class: "small muted", text: "Quoting and paying may be blocked until you set one." })
      ),
      h("div", { class: "card" },
        h("h2", { text: cards.length ? "Set a new rule" : "Set your rule" }),
        ruleForm(payees)
      ),
      platform
    ));
  }

  // ------------------------------------------------------------------- agent
  function resetChat() {
    state.chat = {
      messages: [],
      conversationId: "",
      seq: 0,
      draft: "",
      busy: false,
      payeesLoaded: false
    };
  }

  function newChatMessage(role, text) {
    state.chat.seq += 1;
    return {
      id: "msg_" + state.chat.seq,
      role: role,
      text: text,
      action: null,
      status: "pending",
      error: null,
      fields: null,
      saved: null,
      model: null
    };
  }

  function agentActionType(action) {
    var type = action && action.type ? String(action.type) : "";
    if (type === "quote" || type === "pay" || type === "set_rules" ||
        type === "pause" || type === "resume") {
      return type;
    }
    return "";
  }

  function normalizeAgentAction(action) {
    if (!action || typeof action !== "object") {
      return null;
    }
    return agentActionType(action) ? action : null;
  }

  function agentAmountBase(value) {
    try {
      return parseUsdc(String(value === null || value === undefined ? "" : value));
    } catch (_) {
      return 0;
    }
  }

  function agentAmountText(value) {
    var base = agentAmountBase(value);
    if (!base) {
      return String(value === null || value === undefined ? "?" : value) + " USDC";
    }
    return usdc(base);
  }

  function agentRateInput(micro) {
    var value = Number(micro || 0);
    if (!value || !isFinite(value) || value <= 0) {
      return "";
    }
    return formatAmount(Math.round(value), 6, 0, 6);
  }

  function two(value) {
    return String(value).padStart(2, "0");
  }

  function agentExpiryInput(value) {
    var deadline = expiryMs(value);
    if (!deadline) {
      return "";
    }
    var at = new Date(deadline);
    return at.getFullYear() + "-" + two(at.getMonth() + 1) + "-" + two(at.getDate()) +
      "T" + two(at.getHours()) + ":" + two(at.getMinutes());
  }

  function agentChatErrorText(error) {
    var code = (error && error.code) || "MODEL_UNAVAILABLE";
    var message = (error && error.message) || "The assistant did not answer.";
    if (code === "MODEL_UNAVAILABLE") {
      return "MODEL_UNAVAILABLE \u2014 The assistant is unavailable right now. " +
        "Try again, or use the Send screen. No money moved.";
    }
    return code + " \u2014 " + message + " No money moved.";
  }

  async function renderAgent(token) {
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    if (!state.chat.payeesLoaded) {
      if (!state.chat.messages.length) {
        mount(loadingView("Opening the assistant\u2026"));
      }
      try {
        var payees = await api("GET", "/v1/payees");
        if (token !== state.tokenSeq) {
          return;
        }
        state.payees = Array.isArray(payees) ? payees : [];
        state.chat.payeesLoaded = true;
      } catch (_) {
        // Names are cosmetic; the chat still works without the list.
      }
    }
    if (token !== state.tokenSeq) {
      return;
    }
    if (!hasSession()) {
      await renderSignedOut(token);
      return;
    }
    mount(agentView());
  }

  function agentView() {
    var messages = state.chat.messages;
    var input = h("input", {
      name: "message",
      autocomplete: "off",
      placeholder: "Ask NairaRail\u2026",
      "aria-label": "Message to the assistant",
      value: state.chat.draft || ""
    });
    var send = h("button", {
      class: "btn btn-primary",
      type: "submit",
      text: state.chat.busy ? "Thinking\u2026" : "Send",
      disabled: state.chat.busy
    });
    var form = h("form", { class: "chat-form", novalidate: true }, input, send);
    input.addEventListener("input", function () {
      state.chat.draft = input.value;
    });
    form.addEventListener("submit", submitAgentMessage);

    return h("div", { class: "stack" },
      screenHead("Ask NairaRail", h("span", { class: "badge badge-dev", text: "agent" })),
      h("div", { class: "card card-flat" },
        h("p", { class: "small muted", text: "The assistant can read your rate, rules and saved payees. It never moves money: every quote, rule change, pause or resume is shown as a card and needs your confirmation." })
      ),
      messages.length
        ? h("ol", { class: "chat-list", "aria-live": "polite" }, messages.map(agentMessageNode))
        : h("div", { class: "card chat-empty" },
          h("h2", { text: "What can I help with?" }),
          h("p", { class: "small muted", text: "Ask in your own words. The assistant answers from your account; it does not invent a rate or a destination." }),
          h("ul", { class: "list" },
            h("li", null, h("div", { class: "row-link" }, h("span", { class: "grow", text: "What is the rate?" }))),
            h("li", null, h("div", { class: "row-link" }, h("span", { class: "grow", text: "Show my rules." }))),
            h("li", null, h("div", { class: "row-link" }, h("span", { class: "grow", text: "Pause payouts." })))
          )
        ),
      form,
      state.chat.busy ? h("p", { class: "small muted", text: "Waiting for the assistant\u2026" }) : null,
      h("p", { class: "small muted", text: "Nothing moves from a chat message. A conflict or an unavailable model is shown as plain text." })
    );
  }

  function agentMessageNode(message) {
    if (message.role === "user") {
      return h("li", { class: "chat-msg chat-user" },
        h("div", { class: "chat-bubble" }, h("p", { text: message.text }))
      );
    }
    var error = message.role === "error";
    var card = message.action ? agentActionCard(message) : null;
    return h("li", { class: "chat-msg chat-agent" + (error ? " chat-error" : "") },
      h("div", { class: "chat-bubble" },
        h("p", { text: message.text || "The assistant did not return a reply." })
      ),
      card
    );
  }

  function agentActionCard(message) {
    var action = message.action;
    var type = agentActionType(action);
    if (!type) {
      return null;
    }
    if (message.status === "saved") {
      var title = type === "set_rules"
        ? "Rules saved"
        : (type === "pause" ? "Paused" : (type === "resume" ? "Resumed" : "Done"));
      return h("div", { class: "chat-action card card-ok" },
        h("h3", { text: title }),
        message.saved && message.saved.per_payout_cap_usdc !== undefined
          ? ruleFacts(message.saved)
          : h("p", { class: "small", text: "The API accepted the change. No payout was moved by this chat." })
      );
    }
    if (message.status === "cancelled") {
      return h("div", { class: "chat-action card card-flat" },
        h("p", { class: "small muted", text: "Cancelled. No money moved." })
      );
    }
    var body;
    if (type === "quote" || type === "pay") {
      body = agentQuoteCard(message, action);
    } else if (type === "set_rules") {
      body = agentRulesProposal(message, action);
    } else {
      body = agentPauseProposal(message, action);
    }
    return h("div", { class: "chat-action card" },
      body,
      message.error ? h("p", { class: "form-error", text: message.error }) : null
    );
  }

  function agentQuoteCard(message, action) {
    var payee = findPayee(action.payee_id);
    var name = payee && payee.name ? payee.name : "Payee " + short(action.payee_id, 4);
    var button = h("button", {
      class: "btn btn-primary btn-wide",
      type: "button",
      text: "Get quote",
      disabled: state.chat.busy
    });
    button.addEventListener("click", function () {
      quoteFromAgent(message, action, button);
    });
    return h("div", { class: "stack-tight" },
      h("h3", { text: "Quote " + agentAmountText(action.amount_usdc) }),
      h("p", { class: "small muted", text: "To " + name + ". The firm rate, fee, minimum out and expiry are shown before you sign." }),
      button,
      h("button", {
        class: "btn btn-ghost",
        type: "button",
        text: "Not now",
        on: {
          click: function () {
            message.status = "cancelled";
            renderApp();
          }
        }
      })
    );
  }

  function agentRuleFields(message, action) {
    if (message.fields) {
      return message.fields;
    }
    var approval = action.approval_threshold_usdc;
    if (approval === 0 || approval === "0" || approval === null || approval === undefined) {
      approval = "";
    }
    message.fields = {
      perPayout: action.per_payout_cap_usdc === null || action.per_payout_cap_usdc === undefined
        ? ""
        : String(action.per_payout_cap_usdc),
      weekly: action.weekly_cap_usdc === null || action.weekly_cap_usdc === undefined
        ? ""
        : String(action.weekly_cap_usdc),
      minRate: agentRateInput(action.min_rate_micro),
      approval: approval === "" ? "" : String(approval),
      expiry: agentExpiryInput(action.expires_at)
    };
    return message.fields;
  }

  function agentRulesInput(message, key, label, hint, inputmode) {
    var fields = message.fields;
    var input = h("input", {
      name: key,
      inputmode: inputmode || "decimal",
      autocomplete: "off",
      value: fields[key] || "",
      placeholder: label
    });
    input.addEventListener("input", function () {
      fields[key] = input.value;
    });
    return h("label", { class: "field" },
      h("span", { text: label }),
      input,
      hint ? h("p", { class: "hint", text: hint }) : null
    );
  }

  function agentRulesProposal(message, action) {
    agentRuleFields(message, action);
    var button = h("button", {
      class: "btn btn-primary btn-wide",
      type: "button",
      text: "Confirm rules",
      disabled: state.chat.busy
    });
    button.addEventListener("click", function () {
      confirmAgentRules(message);
    });
    return h("div", { class: "stack-tight" },
      h("h3", { text: "Proposed limits" }),
      h("p", { class: "small muted", text: "These numbers come from what you said. Edit anything before saving. Nothing is saved until you confirm." }),
      h("div", { class: "form-row" },
        agentRulesInput(message, "perPayout", "Per-payout cap (USDC)"),
        agentRulesInput(message, "weekly", "Weekly cap (USDC)")
      ),
      h("div", { class: "form-row" },
        agentRulesInput(message, "minRate", "Minimum rate (NGN per USDC)", "Leave empty if any rate is acceptable."),
        agentRulesInput(message, "approval", "Ask me above (USDC)", "Payouts above this are held.")
      ),
      agentRulesInput(message, "expiry", "Expires (optional)", "Leave empty for no expiry."),
      h("p", { class: "hint-box", text: "The API only quotes and pays inside the rule you save. The platform ceiling is separate." }),
      button,
      h("button", {
        class: "btn btn-ghost",
        type: "button",
        text: "Cancel",
        on: {
          click: function () {
            message.status = "cancelled";
            renderApp();
          }
        }
      })
    );
  }

  function agentPauseProposal(message, action) {
    var paused = action.type === "pause";
    var button = h("button", {
      class: "btn " + (paused ? "btn-danger" : "btn-primary") + " btn-wide",
      type: "button",
      text: paused ? "Pause payouts" : "Resume payouts",
      disabled: state.chat.busy
    });
    button.addEventListener("click", function () {
      confirmAgentRuleState(message, paused, button);
    });
    return h("div", { class: "stack-tight" },
      h("h3", { text: paused ? "Pause payouts?" : "Resume payouts?" }),
      h("p", { class: "small muted", text: paused
        ? "New quotes and scheduled payouts will be blocked until you resume."
        : "The rules API will start allowing payouts again, inside your caps." }),
      button,
      h("button", {
        class: "btn btn-ghost",
        type: "button",
        text: "Cancel",
        on: {
          click: function () {
            message.status = "cancelled";
            renderApp();
          }
        }
      })
    );
  }

  async function submitAgentMessage(event) {
    event.preventDefault();
    if (state.chat.busy || !hasSession()) {
      return;
    }
    var input = event.target.elements.message;
    var text = String((input && input.value) || "").trim();
    if (!text) {
      return;
    }
    state.chat.messages.push(newChatMessage("user", text));
    state.chat.draft = "";
    state.chat.busy = true;
    renderApp();

    var body = { message: text };
    if (state.chat.conversationId) {
      body.conversation_id = state.chat.conversationId;
    }
    try {
      var response = await api("POST", "/v1/chat", body, { timeoutMs: 60000 });
      if (response && response.conversation_id) {
        state.chat.conversationId = String(response.conversation_id);
      }
      var reply = newChatMessage(
        "assistant",
        String((response && response.reply) || "I do not have an answer for that.")
      );
      reply.action = normalizeAgentAction(response && response.action);
      reply.model = response && response.model ? String(response.model) : null;
      state.chat.messages.push(reply);
    } catch (error) {
      if (!hasSession()) {
        state.chat.busy = false;
        renderApp();
        return;
      }
      var failure = newChatMessage("error", agentChatErrorText(error));
      failure.code = (error && error.code) || "MODEL_UNAVAILABLE";
      state.chat.messages.push(failure);
    } finally {
      state.chat.busy = false;
      renderApp();
    }
  }

  async function quoteFromAgent(message, action, button) {
    message.error = null;
    button.disabled = true;
    try {
      var amountBase = agentAmountBase(action.amount_usdc);
      if (!amountBase) {
        throw fail("VALIDATION", "The assistant did not propose a valid amount.");
      }
      if (!action.payee_id) {
        throw fail("VALIDATION", "The assistant did not name a payee.");
      }
      var quote = await api("POST", "/v1/quotes", {
        payee_id: action.payee_id,
        amount_in_usdc: amountBase
      });
      var payee = findPayee(action.payee_id);
      state.quote = quote;
      state.quotePayeeName = payee && payee.name ? payee.name : "";
      state.draft = {
        payeeId: action.payee_id,
        amountText: String(action.amount_usdc || "")
      };
      nav("send/quote");
    } catch (error) {
      button.disabled = false;
      if (error.code === "RULES_REQUIRED") {
        routeToRules(error);
        return;
      }
      if (!hasSession()) {
        renderApp();
        return;
      }
      message.error = errorLine(error);
      renderApp();
    }
  }

  async function confirmAgentRules(message) {
    var fields = message.fields || {};
    var body;
    try {
      var perBase = parseUsdc(fields.perPayout);
      var weeklyBase = parseUsdc(fields.weekly);
      if (perBase > weeklyBase) {
        throw fail("VALIDATION", "The per-payout cap cannot exceed the weekly cap.");
      }
      body = {
        per_payout_cap_usdc: perBase,
        weekly_cap_usdc: weeklyBase,
        min_rate_micro: parseRateMicro(fields.minRate),
        approval_threshold_usdc: parseOptionalUsdc(fields.approval),
        payee_allowlist: []
      };
      var expiresAt = dateToEpoch(fields.expiry);
      if (expiresAt !== null) {
        body.expires_at = expiresAt;
      }
    } catch (error) {
      message.error = errorLine(error);
      renderApp();
      return;
    }
    message.error = null;
    state.chat.busy = true;
    renderApp();
    try {
      var rule = await api("POST", "/v1/rules", body);
      message.status = "saved";
      message.saved = rule;
      state.rulePrompt = null;
      state.rules = [rule].concat(state.rules.filter(function (item) {
        return item.id !== rule.id;
      }));
      toast("Rules saved.");
    } catch (error) {
      message.error = errorLine(error);
    } finally {
      state.chat.busy = false;
      renderApp();
    }
  }

  async function confirmAgentRuleState(message, paused, button) {
    message.error = null;
    state.chat.busy = true;
    button.disabled = true;
    renderApp();
    try {
      var result = await api("POST", paused ? "/v1/rules/pause" : "/v1/rules/resume", {});
      message.status = "saved";
      message.saved = result && result.rule ? result.rule : null;
      toast(paused ? "Payouts paused." : "Payouts resumed.");
    } catch (error) {
      if (error.status === 404 || error.status === 405 || error.code === "NOT_FOUND") {
        message.error = "RULES_UNAVAILABLE \u2014 This build has no pause/resume endpoint on the rules API. No money moved.";
      } else {
        message.error = errorLine(error);
      }
    } finally {
      state.chat.busy = false;
      renderApp();
    }
  }

  // --------------------------------------------------------------- settings
  function renderSettings(token) {
    if (!hasSession()) {
      renderSignedOut(token);
      return;
    }
    var config = state.config;
    var stack = h("div", { class: "stack" },
      screenHead("Settings", h("span", { class: "badge badge-dev", text: "devnet" })),
      h("div", { class: "card" },
        h("h2", { text: "Wallet" }),
        h("p", { class: "small muted", text: "Signed in as:" }),
        h("p", { class: "address", text: state.wallet }),
        h("div", { class: "badges" },
          h("span", { class: state.network === "devnet" ? "badge badge-ok" : "badge badge-warn", text: networkLabel() }),
          state.walletName ? h("span", { class: "badge", text: state.walletName }) : null,
          h("span", { class: "badge badge-info", text: "message auth" })
        ),
        h("p", { class: "small muted", text: "The bearer token lives in this tab's session storage and is removed when you sign out." }),
        h("div", { class: "actions" },
          h("button", {
            class: "btn btn-ghost",
            type: "button",
            text: "Check network",
            on: { click: function () { checkNetwork(); } }
          }),
          h("button", {
            class: "btn btn-danger",
            type: "button",
            text: "Sign out",
            on: { click: signOut }
          })
        )
      ),
      config ? h("div", { class: "card" },
        h("h2", { text: "Network" }),
        h("dl", { class: "kv" },
          kvRow("Cluster", config.cluster, { soft: true }),
          kvRow("RPC", config.rpc, { soft: true }),
          kvRow("Desk", config.desk, { soft: true }),
          kvRow("USDC mint", config.usdc_mint, { soft: true }),
          kvRow("cNGN mint", config.cngn_mint, { soft: true }),
          kvRow("Version", config.version, { soft: true })
        ),
        h("p", { class: "small muted" },
          "cNGN on devnet is an issuer test token. It cannot be redeemed for naira in this build. ",
          h("a", { href: CNGN_URL, target: "_blank", rel: "noopener noreferrer", text: "Read about cNGN at cngn.co" })
        )
      ) : null,
      h("div", { class: "card" },
        h("h2", { text: "Ask NairaRail" }),
        h("p", { class: "small muted", text: "A conversational assistant that can read your rate, rules and payees. It proposes money actions; it never moves money. Every quote, rule change, pause or resume needs your confirmation." }),
        h("div", { class: "actions" },
          h("a", { class: "btn btn-secondary", href: "#/agent", text: "Open the assistant" })
        )
      ),
      h("div", { class: "card" },
        h("h2", { text: "Rules and limits" }),
        h("p", { class: "small muted", text: "Caps, allowlists, minimum rate and approval thresholds are enforced by the API and the desk." }),
        h("div", { class: "actions" },
          h("a", { class: "btn btn-secondary", href: "#/rules", text: "View rules" }),
          h("a", { class: "btn btn-ghost", href: "/docs", text: "API docs" })
        )
      ),
      h("div", { class: "card" },
        h("h2", { text: "About" }),
        h("p", { class: "small muted", text: "NairaRail devnet build. Test funds only. No mainnet path is enabled. cNGN is the Nigerian naira stablecoin issued by WrappedCBDC Ltd." }),
        h("ul", { class: "list" },
          h("li", null, h("a", { class: "row-link", href: CNGN_URL, target: "_blank", rel: "noopener noreferrer" }, h("span", { class: "grow", text: "What is cNGN?" }), h("span", { class: "chev", text: "\u203a" }))),
          h("li", null, h("a", { class: "row-link", href: "/console" }, h("span", { class: "grow", text: "Dev console" }), h("span", { class: "chev", text: "\u203a" }))),
          h("li", null, h("a", { class: "row-link", href: "/health" }, h("span", { class: "grow", text: "API health" }), h("span", { class: "chev", text: "\u203a" }))),
          h("li", null, h("a", { class: "row-link", href: "/v1/public/metrics" }, h("span", { class: "grow", text: "Public metrics" }), h("span", { class: "chev", text: "\u203a" }))),
          h("li", null, h("a", { class: "row-link", href: "/#verify" }, h("span", { class: "grow", text: "Verify a receipt" }), h("span", { class: "chev", text: "\u203a" })))
        )
      )
    );
    mount(stack);
  }

  // ------------------------------------------------------------------ toast
  var toastTimer = null;
  function toast(message) {
    var node = document.querySelector("[data-toast]");
    if (!node) {
      return;
    }
    node.textContent = message;
    node.hidden = false;
    if (toastTimer) {
      clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(function () {
      node.hidden = true;
    }, 3500);
  }

  // ---------------------------------------------------------------- landing
  async function bootLanding() {
    wireReceiptLookup();
    await hydrateLandingRate();
  }

  function wireReceiptLookup() {
    var form = document.querySelector("[data-receipt-lookup]");
    if (!form) {
      return;
    }
    var errorNode = form.querySelector("[data-receipt-error]");
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var input = form.elements.receipt;
      var value = String((input && input.value) || "").trim();
      if (!/^[A-Za-z0-9_-]{3,80}$/.test(value)) {
        setInlineError(errorNode, "That receipt id looks wrong. It starts with rc_.");
        return;
      }
      setInlineError(errorNode, "");
      window.location.href = "/r/" + encodeURIComponent(value);
    });
  }

  async function hydrateLandingRate() {
    var rateNode = document.querySelector("[data-rate]");
    var noteNode = document.querySelector("[data-rate-note]");
    var stateNode = document.querySelector("[data-rate-state]");
    var exampleNode = document.querySelector("[data-example-out]");
    if (!rateNode) {
      return;
    }

    var live = await fetchRate();

    if (!live) {
      var code = (state.rateError && state.rateError.code) || "RATE_UNAVAILABLE";
      rateNode.textContent = "\u2014";
      if (noteNode) { noteNode.textContent = code + " \u00b7 no rate is shown"; }
      if (stateNode) {
        stateNode.textContent = "unavailable";
        stateNode.dataset.tone = "down";
      }
      if (exampleNode) { exampleNode.textContent = "\u2014"; }
      return;
    }

    var status = rateStatus(live);
    rateNode.textContent = rateNaira(live.rate_micro) + " / USDC";
    if (noteNode) {
      noteNode.textContent = "Source " + live.source +
        " \u00b7 observed " + (live.at_iso ? clock(live.at_iso) : "unknown") +
        " \u00b7 " + status;
    }
    if (stateNode) {
      stateNode.textContent = status;
      stateNode.dataset.tone = status === "fresh" ? "live" : (status === "stale" ? "stale" : "down");
    }
    if (exampleNode) {
      var exampleRate = live.rate_out_micro || live.rate_micro;
      var out = (BigInt(5000000) * BigInt(exampleRate)) / BigInt(1000000);
      exampleNode.textContent = naira(out);
    }
  }

  // ------------------------------------------------------------------- boot
  function boot() {
    var page = document.body.dataset.page;
    if (page === "landing") {
      bootLanding();
      return;
    }
    if (page !== "app") {
      return;
    }
    window.addEventListener("hashchange", renderApp);
    var pill = document.querySelector("[data-wallet-pill]");
    if (pill) {
      pill.addEventListener("click", function () { nav("settings"); });
    }
    var stored = readStoredSession();
    if (stored.token && stored.payer) {
      state.token = stored.token;
      state.wallet = stored.payer;
      state.walletName = stored.name;
    } else {
      clearSession(null);
    }
    loadConfig().then(function () {
      if (hasSession()) {
        checkNetwork();
      }
      renderWalletPill();
      renderApp();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
