# Contributing

Thanks for your interest in brave-client. Bug reports, fixes and focused
improvements are welcome.

## Development setup

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Coding-Doctor-Omar/brave-client.git
cd brave-client
uv sync --group dev --extra mcp
uv run brave-client install   # one-off: downloads the browser engine
```

The engine is only needed for live tests and examples; the unit tests run
without it.

## Commands

All of these must pass locally and in CI:

```bash
uv run pytest                 # unit tests (integration tests are opt-in)
uv run pytest -m integration  # live tests: need the browser engine and network
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv build
uv run twine check dist/*
```

## Project layout

```
brave_client/
  client.py, conversation.py   public client and conversation API
  config.py                    ClientConfig (immutable, validated)
  models.py, enums.py          typed results and enums
  exceptions.py                exception hierarchy rooted at BraveAPIError
  cli.py                       `brave-client` command (`install`)
  mcp/                         FastMCP server
  _internal/
    http.py                    Transport: lifecycle, requests, error mapping
    browser.py                 one ShardX browser session and its profile
    bridge.py                  fetch() running inside the page
    rotation.py                new session / next proxy on 4xx and failures
    proxy.py                   proxy pool and quarantine
tests/                         unit tests, plus opt-in integration tests
examples/                      runnable examples (live endpoints)
```

## Guidelines

- Keep the public API small and intentional. New public symbols must be
  documented in the README and re-exported from `brave_client/__init__.py`.
- Everything under `brave_client/_internal/` is private by convention.
- Every non-trivial behavior change needs a test. The transport tests use
  fake browser and bridge objects, so they run without a browser.
- Run `ruff format` before committing; CI enforces it.
- Keep user-visible changes in `CHANGELOG.md` under "Unreleased".

## Releasing (maintainers)

1. Set the new version in `brave_client/_version.py`.
2. Move the "Unreleased" entries in `CHANGELOG.md` under the new version.
3. Commit, tag `vX.Y.Z`, and publish a GitHub release. The `Release` workflow
   builds the package and uploads it to PyPI using trusted publishing.
