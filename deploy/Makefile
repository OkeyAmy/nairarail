# NairaRail deploy helpers.
#
# Run from anywhere:
#   make -f deploy/Makefile backend-up
#   make -f deploy/Makefile backend-test
#
# or from deploy/:
#   make backend-up

ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))..)
DEPLOY := $(ROOT)/deploy
COMPOSE := $(DEPLOY)/docker-compose.yml

.PHONY: backend-up backend-down backend-test e2e logs ps telegram-up backend-reset

# Start api, chaind and worker. Creates deploy/.env from the example on first
# run; the Telegram bot starts only when NR_TELEGRAM_BOT_TOKEN is non-empty.
backend-up:
	@test -f $(DEPLOY)/.env || { cp $(DEPLOY)/.env.example $(DEPLOY)/.env; echo "created deploy/.env from .env.example"; }
	@if ! grep -q '^NR_ADMIN_TOKEN=.\+' $(DEPLOY)/.env; then echo "warning: NR_ADMIN_TOKEN is empty; /v1/admin/* will answer 503"; fi
	@if grep -q '^NR_TELEGRAM_BOT_TOKEN=.\+' $(DEPLOY)/.env; then echo "telegram: token present; bot will start"; else echo "telegram: no token set; bot will be skipped"; fi
	docker compose -f $(COMPOSE) up -d --build

backend-down:
	docker compose -f $(COMPOSE) down

# Local Python test suite (does not need Docker or devnet funds).
backend-test:
	cd $(ROOT) && python -m pytest backend/tests -q

# One devnet payout through every layer. Starts the API/chain if they are not
# already running; exits 2 with SKIP when funding or keypairs are missing.
e2e:
	cd $(ROOT) && python3 backend/scripts/e2e.py

logs:
	docker compose -f $(COMPOSE) logs -f --tail=200

ps:
	docker compose -f $(COMPOSE) ps

telegram-up:
	@test -f $(DEPLOY)/.env || cp $(DEPLOY)/.env.example $(DEPLOY)/.env
	docker compose -f $(COMPOSE) up -d telegram

backend-reset:
	docker compose -f $(COMPOSE) down -v
