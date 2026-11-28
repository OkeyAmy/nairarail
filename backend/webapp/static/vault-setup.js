(() => {
  "use strict";

  const API = "";
  const DEVNET = "https://api.devnet.solana.com";
  const $ = (id) => document.getElementById(id);
  const token = sessionStorage.getItem("nr.token") || "";
  const payer = sessionStorage.getItem("nr.payer") || "";
  const walletName = sessionStorage.getItem("nr.walletName") || "wallet";

  const notice = $("notice");
  const setupSection = $("setup-section");
  const depositSection = $("deposit-section");
  const doneSection = $("done-section");
  const createBtn = $("create");
  const fundBtn = $("fund");

  function show(message, kind = "") {
    notice.hidden = false;
    notice.className = "notice " + kind;
    notice.textContent = message;
  }

  function base64ToBytes(value) {
    const binary = atob(value);
    const out = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
    return out;
  }

  function parseUsdc(raw) {
    const text = String(raw || "").trim().replace(/,/g, "");
    const m = /^(\d{1,12})(?:\.(\d{1,6}))?$/.exec(text);
    if (!m) throw new Error("Enter an amount in USDC, like 1 or 1.25.");
    const frac = (m[2] || "").padEnd(6, "0");
    const base = BigInt(m[1]) * 1000000n + BigInt(frac);
    if (base <= 0n) throw new Error("Enter an amount greater than zero.");
    return Number(base);
  }

  async function api(path, { method = "GET", body } = {}) {
    const response = await fetch(API + path, {
      method,
      headers: {
        authorization: "Bearer " + token,
        "content-type": "application/json",
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (!response.ok || (data && data.ok === false)) {
      throw new Error((data && data.message) || "Request failed (HTTP " + response.status + ").");
    }
    return data;
  }

  function provider() {
    const found = (window.phantom && window.phantom.solana) || window.solana;
    if (!found) throw new Error("No Solana wallet found. Open this page in a browser with Phantom or Solflare.");
    return found;
  }

  async function signAndSend(txBase64) {
    if (!window.solanaWeb3) throw new Error("The Solana library did not load.");
    const web3 = window.solanaWeb3;
    const found = provider();
    await found.connect();
    const live = found.publicKey && found.publicKey.toString ? found.publicKey.toString() : "";
    if (live && payer && live !== payer) {
      throw new Error("The active wallet is " + live.slice(0, 4) + "… but this session belongs to " + payer.slice(0, 4) + "…. Switch the wallet and try again.");
    }
    const tx = web3.Transaction.from(base64ToBytes(txBase64));
    const sent = await found.signAndSendTransaction(tx);
    const signature = typeof sent === "string" ? sent : sent && sent.signature;
    if (!signature) throw new Error("The wallet did not return a signature.");
    const connection = new web3.Connection(DEVNET, "confirmed");
    for (let i = 0; i < 40; i += 1) {
      const status = await connection.getSignatureStatus(signature);
      const value = status && status.value;
      if (value && value.confirmationStatus) return signature;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    throw new Error("The transaction was sent but did not confirm in time. Check the explorer before retrying.");
  }

  async function loadPayees() {
    const payees = await api("/v1/payees");
    const select = $("payee");
    select.innerHTML = "";
    for (const payee of Array.isArray(payees) ? payees : []) {
      const option = document.createElement("option");
      option.value = payee.id;
      option.textContent = payee.name;
      select.appendChild(option);
    }
    if (!select.options.length) {
      throw new Error("Add a saved payee in the app first.");
    }
  }

  async function refreshVault() {
    const vault = await api("/v1/vault");
    if (vault && vault.configured) {
      setupSection.hidden = true;
      depositSection.hidden = false;
      show("Your vault exists. Fund it or open the agent.", "ok");
    } else {
      setupSection.hidden = false;
      depositSection.hidden = true;
    }
  }

  createBtn.addEventListener("click", async () => {
    createBtn.disabled = true;
    try {
      show("Building the mandate transaction…");
      const built = await api("/v1/vault/setup", {
        method: "POST",
        body: {
          payee_id: $("payee").value,
          per_tx_max_usdc: parseUsdc($("per").value),
          window_cap_usdc: parseUsdc($("weekly").value),
          approval_threshold_usdc: 0,
        },
      });
      show("Sign the vault creation in your wallet…");
      const signature = await signAndSend(built.tx_base64);
      show("Confirming the vault on devnet…");
      await api("/v1/vault/finalize", {
        method: "POST",
        body: {
          mandate: built.mandate,
          vault_token: built.vault_token,
          tracker: built.tracker,
          attestation: built.attestation,
          agent: built.agent,
          code_hash: built.code_hash,
          signature,
        },
      });
      setupSection.hidden = true;
      depositSection.hidden = false;
      show("Vault created. Now fund it with USDC.", "ok");
    } catch (error) {
      show(error.message || String(error), "error");
    } finally {
      createBtn.disabled = false;
    }
  });

  fundBtn.addEventListener("click", async () => {
    fundBtn.disabled = true;
    try {
      show("Building the deposit transaction…");
      const built = await api("/v1/vault/deposit", {
        method: "POST",
        body: { amount_usdc: parseUsdc($("deposit").value) },
      });
      show("Sign the deposit in your wallet…");
      await signAndSend(built.tx_base64);
      depositSection.hidden = true;
      doneSection.hidden = false;
      show("Vault funded. The agent can pay from it now.", "ok");
    } catch (error) {
      show(error.message || String(error), "error");
    } finally {
      fundBtn.disabled = false;
    }
  });

  (async () => {
    if (!token || !payer) {
      show("Open this page from the signed-in app so it can use your session.", "error");
      $("create").disabled = true;
      return;
    }
    try {
      await loadPayees();
      await refreshVault();
      show("Signed in as " + walletName + " · " + payer.slice(0, 4) + "…" + payer.slice(-4) + ".");
    } catch (error) {
      show(error.message || String(error), "error");
      $("create").disabled = true;
    }
  })();
})();
