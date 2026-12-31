# D2 Language Idioms and Patterns

Reference guide for authoring D2 diagrams. Covers core diagram shapes, layouts, multi-board structures, and dark mode contrast invariants.

## Direction and Container Hierarchy (C4 Models)

Use `direction: right` or `direction: down` to guide flow. Nest curly braces to define system boundaries and container hierarchy.

```d2
direction: right

system: "Customer Banking Platform" {
  web_app: "Single-Page App" {
    shape: rectangle
  }
  api_service: "Backend API" {
    shape: rectangle
  }
  database: "Relational DB" {
    shape: cylinder
  }

  web_app -> api_service: "REST / JSON"
  api_service -> database: "SQL queries"
}

user: "Customer" {
  shape: person
}
user -> system.web_app: "Visits banking portal"
```

## Sequence Diagrams

Declare `shape: sequence_diagram` at the top level or within a container.

```d2
shape: sequence_diagram

browser: "Browser"
gateway: "API Gateway"
auth: "Auth Service"
orders: "Orders Service"

browser -> gateway: "POST /checkout" {
  gateway -> auth: "Verify token"
  auth -> gateway: "200 OK (User ID)"
  gateway -> orders: "Create order"
  orders -> gateway: "Order #1234"
}
gateway -> browser: "201 Created"
```

## SQL and Entity-Relationship Tables

Declare `shape: sql_table` on table nodes. Field constraints include `primary_key`, `foreign_key`, and `unique`.

```d2
users: {
  shape: sql_table
  id: int {constraint: primary_key}
  email: varchar(255) {constraint: unique}
  created_at: timestamp
}

accounts: {
  shape: sql_table
  id: int {constraint: primary_key}
  user_id: int {constraint: foreign_key}
  balance: decimal(12,2)
  status: varchar(32)
}

users.id -> accounts.user_id: "1:N"
```

## UML Class Diagrams

Declare `shape: class`. Specify visibility with `+` (public), `-` (private), or `#` (protected).

```d2
PaymentProcessor: {
  shape: class
  +apiKey: string
  -secretToken: string
  #retryCount: int

  +authorize(amount: float): boolean
  +capture(txId: string): boolean
  -logAudit(event: string): void
}

StripeGateway: {
  shape: class
  +webhookSecret: string
  +handleWebhook(): void
}

StripeGateway -> PaymentProcessor: "implements"
```

## Grid Layouts

Arrange services or architectural modules in uniform rows and columns using `grid-rows`, `grid-columns`, and `grid-gap`.

```d2
grid-rows: 2
grid-columns: 2
grid-gap: 24

ingestion: "Telemetry Ingestion"
processing: "Stream Processing"
storage: "Time-Series Store"
dashboard: "Metrics Dashboard"

ingestion -> processing -> storage -> dashboard
```

## Multi-Board Diagrams: Layers, Scenarios, Steps

Use multi-board structures to separate levels of detail, operational scenarios, or deployment steps without cluttering the root view.

```d2
direction: right

api: "API Gateway"
service: "Order Service"
api -> service: "RPC call"

layers: {
  observability: {
    metrics: "Prometheus"
    service -> metrics: "Push metrics"
  }
}

scenarios: {
  circuit_breaker_tripped: {
    fallback: "Static Catalog Cache"
    api -> fallback: "Degraded response"
  }
}

steps: {
  drain: {
    api: "Drain active traffic"
  }
  upgrade: {
    service: "Deploy v2 binary"
  }
  traffic: {
    api -> service: "Resume 100% traffic"
  }
}
```

## Tooltips and Clickable Links

Annotate nodes with hover tooltips and safe links for documentation drill-down.

```d2
service: "Authentication Service" {
  tooltip: "Handles OAuth2 and JWT validation"
  link: "https://auth.example.internal/docs"
}
```

Links in rendered SVG and HTML are restricted to safe schemes (`https:`, `http:`, and `#fragment`). Unsafe schemes (`javascript:`, `file:`) are stripped by the sanitizer.

## Local Icons and Bundling

Reference local image assets relative to the `.d2` source file or workspace root:

```d2
service: "Message Queue" {
  icon: ./assets/kafka.svg
}
```

By default, remote icon URLs (`http://`, `https://`, `ftp://`) are rejected by `scan_d2_tree()`. Local icons are bundled directly into SVG output via `--bundle`.

## Layering with `@import`

Split large architectures into base definitions and overlays using `@import` and spread syntax (`...@`):

```d2
# File: base.d2
direction: right
client -> api -> db

# File: overlay.d2
...@base.d2

# Add monitoring overlay without mutating base.d2
monitor: "Datadog Agent"
api -> monitor: "Spans"
```

Workspace confinement prohibits absolute paths or `..` directory traversal in import paths.

## Dark Mode Contrast Rules (`terrastruct/d2#831`)

D2 compiles diagrams against both Neutral Default (light theme `0`) and Dark Mauve (dark theme `200`). Hardcoded light fills (for example `style.fill: "#ffffff"`) cause illegible text and low contrast when dark theme is active.

### Recommended contrast patterns

1. **Avoid hardcoded hex fills**: Let D2 theme engines manage background contrast for shapes and containers.
2. **Use semantic strokes**: Differentiate statuses with explicit stroke colors instead of background fills:
   ```d2
   healthy_node.style.stroke: "#10b981"
   failed_node.style.stroke: "#ef4444"
   ```
3. **Use border dashes**: Highlight transient, optional, or planned components with dashes:
   ```d2
   future_service.style.stroke-dash: 4
   ```
4. **Use badges or labels**: Append text tags (such as `[DEPRECATED]` or `[CANARY]`) in node labels rather than color-only indicators.
