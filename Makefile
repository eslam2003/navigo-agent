.PHONY: lint test security

lint:
	uv run ruff check . && uv run ruff format --check .

test:
	uv run pytest

# pip-audit + bandit + gitleaks history (scripts/security.sh). Windows without make:
#   sh scripts/security.sh
security:
	sh scripts/security.sh
