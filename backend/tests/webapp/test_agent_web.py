"""Contract tests for the web chat surface (``#/agent``).

These tests never execute JavaScript. They assert the script the browser gets:
the chat endpoint, the three action cards, the confirmation gate before
``/v1/rules``, the existing quote/sign flow, and the absence of dev headers or
invented caps.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2] / "webapp"
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")


def between(start: str, end: str) -> str:
    """A slice of app.js from one marker to the next."""

    begin = JS.index(start)
    finish = JS.index(end, begin)
    return JS[begin:finish]


def agent_block() -> str:
    return between(
        "// ------------------------------------------------------------------- agent",
        "// --------------------------------------------------------------- settings",
    )


# --------------------------------------------------------------- route and call
def test_agent_route_and_shell(client: TestClient) -> None:
    assert 'if (route === "agent") { renderAgent(token); return; }' in JS
    assert 'href: "#/agent"' in JS
    assert "function renderAgent(" in JS
    assert "function agentView(" in JS

    shell = client.get("/app/agent")
    assert shell.status_code == 200
    assert 'name="nr-route" content="agent"' in shell.text
    # The chat does not need a new asset or a second script. The compiled
    # React shell (web/dist) has one module script plus its noscript tag.
    assert shell.text.count("<script") <= 2


def test_agent_posts_to_v1_chat_with_the_conversation_id() -> None:
    submit = between("async function submitAgentMessage(", "async function quoteFromAgent(")
    assert 'api("POST", "/v1/chat", body' in submit
    assert "var body = { message: text };" in submit
    assert 'body.conversation_id = state.chat.conversationId' in submit
    assert 'response.conversation_id' in submit
    # The bearer is attached by the shared api() helper; the chat call is never
    # anonymous.
    assert "noAuth" not in submit
    assert "Authorization" in JS
    assert 'headers.Authorization = "Bearer " + state.token' in JS


def test_agent_renders_quote_rules_and_pause_cards() -> None:
    block = agent_block()
    assert 'type === "quote" || type === "pay"' in block
    assert 'type === "set_rules"' in block
    assert 'type === "pause" || type === "resume"' in block
    assert "function agentQuoteCard(" in block
    assert "function agentRulesProposal(" in block
    assert "function agentPauseProposal(" in block
    assert '"Confirm rules"' in block
    assert '"Get quote"' in block
    assert '"Confirm pause"' not in block  # the label is built from state
    assert 'paused ? "Pause payouts" : "Resume payouts"' in block


def test_agent_quote_uses_the_existing_quote_and_sign_flow() -> None:
    quote = between("async function quoteFromAgent(", "async function confirmAgentRules(")
    assert 'api("POST", "/v1/quotes"' in quote
    assert "payee_id: action.payee_id" in quote
    assert "amount_in_usdc: amountBase" in quote
    assert "state.quote = quote;" in quote
    assert 'nav("send/quote")' in quote
    assert "routeToRules(error)" in quote


# -------------------------------------------------------------- rules gating
def test_agent_rules_are_a_proposal_and_are_never_auto_saved() -> None:
    submit = between("async function submitAgentMessage(", "async function quoteFromAgent(")
    proposal = between("function agentRulesProposal(", "function agentPauseProposal(")
    confirm = between("async function confirmAgentRules(", "async function confirmAgentRuleState(")

    # The reply handler only renders the proposal.
    assert "/v1/rules" not in submit
    assert "/v1/rules" not in proposal
    assert "confirmAgentRules(message)" in proposal
    assert '"Confirm rules"' in proposal

    # The POST happens only in the confirmation function.
    assert 'api("POST", "/v1/rules", body)' in confirm
    assert agent_block().count('api("POST", "/v1/rules"') == 1


def test_agent_rules_fields_come_from_the_proposal() -> None:
    fields = between("function agentRuleFields(", "function agentRulesInput(")
    for key in (
        "action.per_payout_cap_usdc",
        "action.weekly_cap_usdc",
        "action.min_rate_micro",
        "action.approval_threshold_usdc",
        "action.expires_at",
    ):
        assert key in fields, key

    block = agent_block()
    # No platform ceiling and no invented cap is copied into the proposal.
    for forbidden in (
        "state.config.max_payout_usdc",
        "state.config.weekly_cap_usdc",
        "5_000_000",
        "20_000_000",
        "5000000",
        "20000000",
    ):
        assert forbidden not in block, forbidden

    # The form is editable, not a fixed pair of numbers.
    assert 'agentRulesInput(message, "perPayout"' in block
    assert 'agentRulesInput(message, "weekly"' in block
    assert 'agentRulesInput(message, "minRate"' in block
    assert 'agentRulesInput(message, "approval"' in block


def test_agent_pause_and_resume_confirm_before_the_rules_api() -> None:
    state = between("async function confirmAgentRuleState(", "// --------------------------------------------------------------- settings")
    assert 'paused ? "/v1/rules/pause" : "/v1/rules/resume"' in state
    assert 'api("POST", paused' in state

    pause = between("function agentPauseProposal(", "async function submitAgentMessage(")
    assert "confirmAgentRuleState(message, paused, button)" in pause
    # Rendering the card never calls the API.
    assert 'api("POST"' not in pause


# ----------------------------------------------------------- model / safety
def test_model_unavailable_is_plain_chat_and_moves_nothing() -> None:
    error = between("function agentChatErrorText(", "async function renderAgent(")
    assert "MODEL_UNAVAILABLE" in error
    assert "No money moved." in error

    submit = between("async function submitAgentMessage(", "async function quoteFromAgent(")
    assert 'newChatMessage("error"' in submit
    assert "agentChatErrorText(error)" in submit

    # The deterministic replies and model-null replies are plain chat: an
    # action is rendered only when the response carries one.
    assert "normalizeAgentAction(response && response.action)" in JS
    assert "function normalizeAgentAction(" in JS


def test_agent_has_no_dev_header_and_no_hardcoded_rate() -> None:
    block = agent_block()
    for forbidden in ("X-Dev-", "X-BOT-TOKEN", "X-Telegram", "NR_TEST_PAYER", "/tmp/"):
        assert forbidden not in block, forbidden
    assert "\u20a61,400" not in block
    assert "state.config.rate" not in block
    assert "config.rate_micro" not in block


def test_chat_styles_exist() -> None:
    assert ".chat-list" in CSS
    assert ".chat-msg" in CSS
    assert ".chat-bubble" in CSS
    assert ".chat-form" in CSS
    assert ".chat-action" in CSS
