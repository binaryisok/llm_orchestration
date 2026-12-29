check:
	uv sync --locked
	uv run --no-sync ruff check
	uv run --no-sync ruff format --check
	uv run --no-sync mypy app tests
	uv run --no-sync pytest -q

smoke:
	docker build -t jee-models .
	@set -e; id=$$(docker run -d jee-models); \
	trap 'docker rm -f "$$id" >/dev/null' EXIT; \
	docker exec "$$id" python -c 'import time,json,urllib.request as u; time.sleep(3); assert json.load(u.urlopen("http://localhost:8000/health",timeout=5)) == {"status":"ok"}'
