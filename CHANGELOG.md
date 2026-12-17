# Changelog

## 0.2.0
- Config can also come from environment variables (postcode, city, street, house_number).
- Server now starts without a config file and lists its tools; tool calls return a clear setup error (fixes registry inspection).
- Much more detailed tool descriptions: purpose, when to use which tool, return structure, parameter semantics.
- Read-only / idempotent tool annotations and titles.
- Unit tests (pytest) and GitHub Actions CI.
- Dockerfile, `glama.json`, SECURITY.md.

## 0.1.0
- Initial release: `get_collections`, `get_next_pickup`, `get_config_summary`.
