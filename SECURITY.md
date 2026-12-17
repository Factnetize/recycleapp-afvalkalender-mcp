# Security policy

- The server is read-only: it only sends GET/POST lookups to the public RecycleApp.be API and never writes anything.
- Your address stays in a local `config.json` (git-ignored). It is masked as `[ADDRESS]` in tool answers, error messages and logs.
- No tokens or API keys are used or stored.

Found a problem? Open a private security advisory on GitHub (Security tab) or an issue without sensitive details.
