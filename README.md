# Enterprise Ops Bridge (`mcp-bridge`)

A secure, extensible **Model Context Protocol (MCP)** server and agent client ecosystem written in Python 3.11+. It bridges LLM reasoning (Claude Desktop, Cursor IDE, or custom Python agents) with relational databases and Kubernetes diagnostics while enforcing AST-level read-only SQL verification, Pydantic v2 validation, and sensitive data anonymization.

## Demo

![Enterprise Ops Bridge Demo](assets/demo.gif)

Recorded with [VHS](https://github.com/charmbracelet/vhs) from [assets/demo.tape](assets/demo.tape).

## Architecture

```mermaid
flowchart LR
    Clients["MCP Clients (Claude Desktop / Cursor / Python ClientSession)"]
    Transport["Transport Layer (stdio JSON-RPC 2.0 / FastAPI SSE)"]
    Server["Enterprise MCP Server (mcp_server.server)"]
    Security["Security Middleware (sqlglot AST Verifier + Secret Sanitizer)"]
    DB["Relational DB (PostgreSQL / SQLite)"]
    K8s["Kubernetes API (CoreV1Api / Demo Mode)"]
    Health["Cloud & Health Probes (sys://health, boto3)"]

    Clients --> Transport
    Transport --> Server
    Server --> Security
    Security --> DB
    Server --> K8s
    Server --> Health
```

### Request & Security Flow

```mermaid
sequenceDiagram
    participant Client as MCP Client
    participant Server as Enterprise MCP Server
    participant AST as sqlglot AST Validator
    participant DB as Relational DB
    participant Sanitizer as Secret Sanitizer

    Client->>Server: initialize (stdio / SSE)
    Client->>Server: read_resource("db://schema/orders")
    Server-->>Client: Markdown DDL and constraints
    Client->>Server: call_tool("execute_readonly_sql", query, max_rows)
    Server->>AST: validate_and_enforce_readonly_sql(query, max_rows)
    alt Mutating, DDL, or multi-statement SQL
        AST--xServer: Raise SqlSafetyError before opening DB connection
        Server-->>Client: ToolResult(success=False, error="Validation error...")
    else Valid pure SELECT query
        AST-->>Server: Normalized SQL with enforced LIMIT
        Server->>DB: Execute inside read-only transaction
        DB-->>Server: Raw rows
        Server->>Sanitizer: Redact sensitive keys and credential patterns
        Sanitizer-->>Server: Sanitized rows
        Server-->>Client: ToolResult(success=True, data=rows)
    end
```

## Features

- **MCP Tools (`@mcp.tool`)**
  - `execute_readonly_sql(query, max_rows=50)`: Parses SQL via `sqlglot`, rejects all mutating/DDL/transaction statements (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `COMMIT`, `ROLLBACK`, `SELECT ... INTO`, multi-statement queries, locking clauses) **before** any DB connection is opened, enforces/clamps `LIMIT`, executes in a read-only transaction, and sanitizes sensitive fields.
  - `describe_db_table_schema(table_name)`: Inspects columns, data types, nullability, primary keys, foreign keys, and indexes via SQLAlchemy.
  - `inspect_k8s_workload(namespace="default", service_name=None)`: Retrieves pod phases, container states, restart counts, and recent warning/error events (supports live `CoreV1Api` or deterministic `MCP_DEMO_MODE=1`).
- **MCP Resources (`@mcp.resource`)**
  - `db://schema/{table_name}`: Returns table DDL and column table in Markdown.
  - `sys://health`: Returns a JSON health summary across database, Kubernetes, and AWS CloudWatch clients.
- **MCP Prompts (`@mcp.prompt`)**
  - `incident_triage_prompt`: Guided workflow for triaging service incidents.
  - `sql_generation_prompt`: Guided schema-first read-only SQL synthesis.
- **Dual Transports**
  - **Stdio Mode**: `python -m mcp_server.cli run-stdio`
  - **SSE Mode**: `python -m mcp_server.cli run-sse --host 127.0.0.1 --port 8000` (`GET /sse`, `POST /messages`, `GET /health`)

## Setup & Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

Optional PostgreSQL driver:

```bash
.venv/bin/pip install -e ".[postgres]"
```

## Configuration

| Environment Variable | Description | Default |
| --- | --- | --- |
| `DATABASE_URL` | SQLAlchemy database URL (e.g. `postgresql://...` or `sqlite:///...`) | Unset |
| `MCP_SQL_DIALECT` | Explicit `sqlglot` dialect override (`postgres`, `sqlite`) | Auto-detected |
| `KUBECONFIG` | Path to Kubernetes config file | In-cluster / default kubeconfig |
| `AWS_REGION` | Optional AWS region for CloudWatch health check | Unset |
| `MCP_DEMO_MODE` | Set to `1`/`true` for deterministic K8s demo workloads | `false` |
| `MCP_ANONYMIZE_SENSITIVE_DATA` | Redact secrets, tokens, and credential patterns | `true` |
| `MCP_HOST` / `MCP_PORT` | Bind address and port for SSE server | `127.0.0.1` / `8000` |

### Claude Desktop Integration

See [config/claude_desktop_config.json](config/claude_desktop_config.json):

```json
{
  "mcpServers": {
    "enterprise-ops-bridge": {
      "command": "python",
      "args": ["-m", "mcp_server.cli", "run-stdio"],
      "env": {
        "DATABASE_URL": "postgresql://readonly_user:secret@localhost:5432/enterprise_db",
        "KUBECONFIG": "/home/d/.kube/config"
      }
    }
  }
}
```

## Running & Examples

Run in `stdio` mode:

```bash
make run-stdio
```

Run in `SSE` mode on port `8000`:

```bash
make run-sse
```

Run the standalone sample client (seeds a temporary SQLite DB, spawns the stdio server, inspects schema, runs read-only SQL, and checks `sys://health`):

```bash
.venv/bin/python examples/agent_client.py
```

Build the non-root container image:

```bash
make docker-build
```

## Verification

Run the full quality gate (unit, protocol conformance, end-to-end tests, linter, and strict typechecker):

```bash
make test
make lint
make typecheck
```
