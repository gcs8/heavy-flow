# Contributing

Keep pull requests small, focused, and plain. One fix or one narrow change per pull request is easier to review and test. Open an issue first if you want to discuss a larger change.

## Privacy rules

Never commit or paste:

- Real IP addresses, host names, network names, or serial numbers
- Passwords, API tokens, OIDC secrets, webhook URLs, or backup archives
- Real packet captures, flow dumps, or screenshots showing private networks

Use RFC 5737 documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) or `10.200.0.0/16` with made-up names in tests and examples.

## Running the tests

Create a Python 3.12 virtual environment from the hashed development lock and fetch the pinned ClickHouse binary:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.lock
CLICKHOUSE=$(dev/fetch-clickhouse.sh /tmp/hf-clickhouse)
```

Run the suites:

```sh
# API, managed mode, worker, and safety tests
CLICKHOUSE="$CLICKHOUSE" .venv/bin/python -m pytest

# Rollup SQL proof (small synthetic day)
CLICKHOUSE="$CLICKHOUSE" DAYS=1 SWITCH=130000 GATEWAY=200000 dev/prove.sh

# Row-read benchmark against dev/benchmark.json
CLICKHOUSE="$CLICKHOUSE" .venv/bin/python -m pytest -qs tests/benchmark.py

# Browser UI tests
.venv/bin/python -m playwright install chromium-headless-shell
CLICKHOUSE="$CLICKHOUSE" .venv/bin/python -m pytest tests_ui
```

Run the repository checks:

```sh
.venv/bin/python scripts/dependency_locks.py check
.venv/bin/python scripts/check_licenses.py
.venv/bin/python scripts/check_settings_docs.py
```

## Dependencies and releases

- Runtime packages in `requirements.txt` must use permissive licenses only (see [docs/licensing.md](docs/licensing.md)).
- After changing `requirements.txt` or `requirements-dev.txt`, regenerate both locks with `python scripts/dependency_locks.py update`.
- See [docs/releasing.md](docs/releasing.md) for how tagged releases are built and scanned.
