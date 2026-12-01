# Assistants (legacy name)

The public API is now the **connector API**: see [connectors.md](connectors.md). The code and
CLI still use the word "assistant" for the credential in some places; "connector" is the
open-source name.

The old ticket-submission endpoint `POST /api/v1/tickets` is replaced by
`POST /api/v1/triggers`. `GET /api/v1/tickets` remains the read API.
