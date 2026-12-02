# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-02

First release of brave-client, a re-implementation of
[brave-api-python](https://github.com/iqbalmh18/brave-api) 1.1.1 (MIT) that
makes its requests from a real browser.

### Changed

- Requests are made with `fetch()` inside a ShardX browser page instead of
  `curl_cffi`, which Brave answers with HTTP 403 on `/ask/__data.json`.
- Proxies rotate once per browser session instead of per request.
- A 4xx response, a lost browser, or a proxy failure starts a new session
  (new profile, next proxy) and retries, up to `max_retries` times per call.
- Package renamed: `brave-client` on PyPI, `brave_client` to import,
  `brave-client-mcp` for the MCP server.
- No headers are forced; `extra_headers` are sent except for headers the
  browser controls itself.

### Added

- `brave-client install`: downloads the browser engine (`shardx install`), runs
  the browser once on a temporary profile for the host OS, and deletes it.
- `headless` option (default `True`) and the `BRAVE_HEADLESS` MCP variable.

### Removed

- The `impersonate` and `user_agent` options, which only applied to the old
  HTTP engine; passing them now raises a validation error.
- `curl-cffi` dependency, `socks4`/`socks4a` proxy schemes, and the hosted
  documentation site (the README and `examples/` replace it).
