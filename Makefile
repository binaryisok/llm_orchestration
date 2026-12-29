check:
	uv sync --locked
	uv run --no-sync python -m app.evals
	uv run --no-sync ruff check
	uv run --no-sync ruff format --check
	uv run --no-sync mypy app tests
	uv run --no-sync pytest -q

smoke:
	docker build --provenance=false -t jee-models .
	@set -e; id=$$(docker run -d jee-models); \
	trap 'docker rm -f "$$id" >/dev/null' EXIT; \
	docker exec "$$id" python -c 'import time,json,urllib.request as u; time.sleep(3); assert json.load(u.urlopen("http://localhost:8000/v1/health",timeout=5)) == {"status":"ok"}'
	@set -e; volume=$$(docker volume create); \
	trap 'docker volume rm "$$volume" >/dev/null' EXIT; \
	docker run --rm -v "$$volume:/data" jee-models .venv/bin/python -c 'from app.ledger import Ledger; Ledger("/data/test.sqlite", 10).reserve("u","r","test",9)'; \
	docker run --rm -v "$$volume:/data" jee-models .venv/bin/python -c 'from app.ledger import Ledger; assert Ledger("/data/test.sqlite", 10).spent("u")==9'

release-check: check service-smoke

service-smoke: smoke
	bash deploy/smoke.sh
