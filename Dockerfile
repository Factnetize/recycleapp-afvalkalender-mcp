# Container for MCP registries (e.g. Glama) and anyone who prefers Docker.
# Run: docker run -i -v /path/to/config.json:/config/config.json recycle-mcp
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY recycle_mcp.py ./

ENV RECYCLE_CONFIG=/config/config.json
# stdio MCP server. Without a config file it still starts and lists its tools;
# tool calls then return a setup error.
ENTRYPOINT ["uv", "run", "--frozen", "--no-dev", "recycle_mcp.py"]
