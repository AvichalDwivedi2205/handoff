# Official Go SDK GetTask comparator

This read-only server passes each authenticated request through the A2A Go SDK's JSON-RPC transport and default request handler. The handler calls a SQLite implementation of the SDK's TaskStore interface, applies the requested history limit and serializes the typed task. The fixture authenticates one caller using STATUS_BEARER. Its prepared statement looks up the caller and task ID together using the composite primary key. The process allows ten SQLite connections, matching the ten HTTP clients. Each successful request reads and decodes the full stored task. [Upstream transport](https://github.com/a2aproject/a2a-go/blob/c746bfd5e4db3806d423d0cea15dbf0919f9bbfa/a2asrv/jsonrpc.go) · [Upstream GetTask handler](https://github.com/a2aproject/a2a-go/blob/c746bfd5e4db3806d423d0cea15dbf0919f9bbfa/a2asrv/handler.go)

The benchmark build uses Go 1.27.4, SDK v2.9.0 and go-sqlite3 v1.14.53 linked to the system SQLite library. The measured environment uses darwin/arm64 and SQLite 3.54.1. The Go SDK emits UTC timestamps at millisecond precision and a trailing line feed after each success envelope. Both are retained in the timed HTTP response. The repository’s go.sum pins module digests. [SDK release](https://github.com/a2aproject/a2a-go/releases/tag/v2.9.0)

From this directory, with a C compiler and SQLite development files installed, build and inspect the executable.

```sh
go mod verify
CGO_ENABLED=1 go build -tags libsqlite3 -trimpath -buildvcs=false -o /tmp/go-peer .
go version -m /tmp/go-peer
/tmp/go-peer version
```

The parent runner supplies the same fixture to each implementation. To start this comparator by hand, pass an array of records containing an owner (the string `owner` or `other`) and a complete A2A Task in the `task` field. Use a fresh database path for each new block.

```sh
/tmp/go-peer seed tasks.sqlite < fixture.json
STATUS_BEARER=local-test-token /tmp/go-peer sdk tasks.sqlite
```

The process prints its loopback port on startup. Clients send GetTask to `POST /a2a` with the configured bearer. A wrong token yields HTTP 401. An inaccessible task yields JSON-RPC error −32001.
