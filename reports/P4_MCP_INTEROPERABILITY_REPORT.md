# P4 MCP interoperability report

## Automated official SDK

`mcp==1.30.0` is pinned in `pyproject.toml`. `tests/test_mcp_transport.py` uses
`mcp.client.streamable_http.streamable_http_client` and
`mcp.client.session.ClientSession` over an ASGI HTTP boundary. With a
disposable seeded PostgreSQL database it initializes, discovers all 11 tools,
executes search → menu → cart → preview → place → track → cancel, and verifies
unknown argument rejection, and asserts the SDK initialize response contains a
negotiated protocol version. It also starts a real Uvicorn TCP listener and
exercises all 11 tools through the official SDK, validates every discovered
output schema and structured/text equivalence, completes the challenge,
preview, place, track and cancel lifecycle, and checks persisted order and
placement-receipt state. The fixture validates the disposable target before
schema deletion, schema creation and seeding, and before cleanup.

## Inspector / public HTTPS

No public deployment or MCP Inspector session was available from this
workstation. Therefore this report does not claim a fabricated Inspector
transcript. Before release, connect Inspector to the deployed backend hostname
(`MCP_ALLOWED_HOSTS`) with a fresh eval token and record:

1. negotiated protocol version and `tools/list` schemas;
2. the normal and INR 2,001 high-value confirmation flows;
3. missing/expired/foreign token and cross-user isolation responses;
4. `/mcp` and `/mcp/` no-redirect behavior, Origin and Host rejection;
5. the sanitized transcript and deployment URL in the release evidence bundle.

The transport configuration already allows absent Origin for native clients,
rejects unknown/null Origin, and keeps SDK DNS-rebinding protection enabled.
