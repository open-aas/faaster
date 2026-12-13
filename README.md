# Faaster

**Fa**ster **A**sset **A**dministration **S**hell **T**ype 2 ov**er** OPC UA

> An open-source Python framework for automated deployment of Reactive Asset Administration Shell (Type 2) over OPC UA.

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org)
[![OPC UA](https://img.shields.io/badge/OPC%20UA-Type%202-green)](https://opcfoundation.org)
[![AAS](https://img.shields.io/badge/AAS-V3.2%20IDTA--01001-orange)](https://industrialdigitaltwin.org)

---

## Overview

The **Asset Administration Shell (AAS)** is the cornerstone of digital representation and interoperability in Industry 4.0, acting as the central element of the RAMI 4.0 reference model. A Reactive AAS (Type 2) exposes a standardized programming interface (API) that allows external systems to read and write asset data in real time — with OPC UA as the recommended protocol for its implementation.

However, implementing a Reactive AAS (Type 2) over OPC UA still requires significant manual effort, particularly in:

- Building the OPC UA address space from scratch
- Enabling Historical Data Access (HDA) for selected variables
- Configuring event-based monitoring and threshold alerts
- Integrating proprietary device protocols (MQTT, Modbus, BLE, etc.)

**Faaster** automates all of these tasks from a JSON-serialized AAS V3 metamodel, enabling the deployment of a fully functional OPC UA server in under one minute — with zero additional programming beyond the device integration layer.

Detailed guides (architecture, AAS → OPC UA mapping, extensions, HDA, security, CLI, development)
live in [`docs/`](docs/index.md).

---

## Key Features

- **Automatic AAS V3 Parser** — Parses the AAS V3 metamodel (JSON) and maps it to an OPC UA address space, including full validation of the AASd constraints of AAS V3.2 (IDTA-01001)
- **Selective HDA** — Enables Historical Data Access for dynamic variables (Qualifier `faaster:dynamic`), with configurable time-series backends (TimescaleDB, or SQLite on edge gateways)
- **Policy-driven storage** — HDA aggregation and retention policies defined directly in the AAS model via `Extension` elements (`faaster:hda:*`), aligned with industrial standards such as IEC 61000-4-30 and ANEEL Module 8
- **Threshold-based OPC UA events** — Configurable event generation via JSON configuration file, with custom `EventType` derived from `BaseEventType`
- **Declarative asset binding** — Connects the AAS to the physical asset from the *Asset Interfaces Description* (IDTA 02017) and *Asset Interfaces Mapping Configuration* (IDTA 02027) submodels, with no asset-specific code; built-in OPC UA client driver, other protocols as plugins
- **Extension mechanism** — User-defined runtime extensions via Python scripts or packages loaded from the `sources/` directory, receiving a `SubmodelContext` with full access to the OPC UA address space and node registry
- **OPC UA Security** — Standalone X.509 certificate management (self-signed bootstrap + PKI store per OPC 10000-12 Annex F) with configurable security policies (`basic256`, `aes128`, `aes256`) and modes (`sign`, `sign-and-encrypt`)
- **GDS Integration** — Application registration and Pull Certificate Management against an OPC UA Global Discovery Server (OPC 10000-12 §6–7), including automatic TrustList updates
- **Automatic LDS registration** — Registers the server in the OPC UA Local Discovery Service (LDS) with periodic re-registration
- **Edge-ready** — Runs on any Linux device with a Python interpreter, from conventional servers to embedded edge devices

---

## Architecture

Faaster initializes in the following sequential steps:

```
1. OPC UA server configuration  →  endpoint, build_info
2. PKI bootstrap                →  certificate generation/loading (if --pki-dir)
3. Security policies            →  security mode + trust store configuration
4. AAS metamodel loading        →  JSON parsing + AASd constraint validation
5. Address space construction   →  automatic OPC UA node generation
6. Extension loading            →  user scripts/packages loaded from sources/
7. HDA initialization           →  time-series backend + node historization
8. Main server loop             →  OPC UA server running + LDS/GDS registration
```

### AAS V3 → OPC UA Mapping

| AAS V3 Element              | OPC UA Type               |
|-----------------------------|---------------------------|
| AAS, Submodel, SubmodelElementCollection | ObjectType   |
| SubmodelElementList         | ObjectType; items as children named `[0]`, `[1]`… (they have no idShort, AASd-120) |
| Entity                      | ObjectType with `EntityType`, `GlobalAssetId`, `SpecificAssetIds`; statements as children |
| RelationshipElement         | ObjectType with `First`/`Second` keys folders |
| AnnotatedRelationshipElement | as RelationshipElement, annotations under `Annotations` |
| Property                    | VariableType (DataVariable) |
| MultiLanguageProperty, Range, File, Blob, ReferenceElement, BasicEventElement, Capability | ObjectType with the element attributes |
| Operation                   | MethodType                |

The metadata properties (`IdShort`, `ModelType`, `Category`…) share the parent with the child
elements; a duplicated BrowseName is added as `name_2`, `name_3`… with a warning.

Dynamic variables — values updated by the extension and eligible for HDA — are marked with the
**Qualifier `faaster:dynamic`** and are included in the historized node list, avoiding the
overhead of historizing all nodes:

```json
{
  "idShort": "Voltage", "modelType": "Property", "valueType": "xs:double",
  "qualifiers": [
    { "type": "faaster:dynamic", "kind": "ValueQualifier", "valueType": "xs:boolean", "value": "true" }
  ]
}
```

`category: VARIABLE` is still accepted but deprecated (the `category` attribute is deprecated
since AAS v3.1); the parser logs `aas_parser.dynamic.category_deprecated` for it.

---

## Validation before deployment

`--validate-only` loads the model and analyses the extensions **without starting the server**
and exits with code `1` when a blocking stage fails (stages numbered as in the deployment
pipeline of the Faaster Twin Manager):

| Stage | Checks | Blocking |
|---|---|---|
| 4 metamodel | the model loads and passes the AAS V3 constraints (AASd) | yes |
| 6 operations | every Operation has a `snake_case` method in the extension class | warning |
| 7 extensions | the extension parses and defines the expected class; every literal `context.get_node("…")` points to a dynamic variable (or its `Value@level` HDA node). A submodel with dynamic variables or Operations but **no** extension is only a warning: values stay static and Operations return `[]` | yes |
| 8 dynamic | `faaster:dynamic` is a boolean; `faaster:hda:*` policies are valid and only on dynamic variables; Extension names are unique (AASd-077) | yes |

```bash
python server.py -m models/my_asset.json --validate-only                          # text
python server.py -m models/my_asset.json --validate-only --report-format json \
  --sources sources/                                                               # JSON on stdout, logs on stderr
```

Extensions are parsed (AST), **never imported or executed**: validation is safe to run on
untrusted packages. The JSON report carries the Faaster version that validated the model.

## Runtime diagnostics over OPC UA

After loading the extensions, Faaster publishes `Objects/FaasterRuntime` in its namespace
(`urn:faaster:server`), so health and runtime metrics are read over the same OPC UA session as
the data — no extra port:

| Variable | Type | Content |
|---|---|---|
| `Version` | String | Faaster version |
| `StartedAt` | DateTime | when the runtime finished starting (UTC) |
| `ExtensionsLoaded` | String[] | submodel idShorts whose extension loaded |
| `ExtensionsFailed` | String[] | `"<idShort>: <category>"`: `import_error: <ExceptionType>`, `class_not_found` or `init_error: <ExceptionType>` |
| `ExtensionErrors` | Int32 | number of failed extensions |

A failing extension does not stop the server (the twin keeps serving its model), so this is
where a manager such as the Faaster Twin Manager detects it. Failures of an extension's `init()`, which runs in
the background after start, are added to these variables when they happen. Only the category and the exception type are
published — never the exception message, which may carry credentials or internal addresses and
would be readable by any OPC UA client; the full message stays in the runtime log.

## HDA Policy via AAS Extensions (*Development)

Faaster introduces a novel approach to HDA configuration: **storage policies are defined in the AAS model itself**, not in the monitoring system. This means the policy travels with the asset throughout its lifecycle, independent of which monitoring platform is in use.

Policies are declared as `Extension` elements with the `faaster:hda:` prefix — a legitimate use of the AAS V3 Extension mechanism, designed precisely for proprietary and temporary information that does not require global interoperability.

### Sample mode (raw data + continuous aggregates)

```json
{
  "idShort": "Voltage",
  "qualifiers": [{ "type": "faaster:dynamic", "kind": "ValueQualifier", "valueType": "xs:boolean", "value": "true" }],
  "extensions": [
    { "name": "faaster:hda:mode",          "value": "sample"       },
    { "name": "faaster:hda:levels",        "value": "1min,1hour,1day" },
    { "name": "faaster:hda:retention:raw", "value": "30 days"      },
    { "name": "faaster:hda:retention:1min","value": "1 year"       }
  ]
}
```

### Aggregate mode (window-based, e.g. ANEEL 15-minute intervals)

```json
{
  "idShort": "ActiveEnergy",
  "qualifiers": [{ "type": "faaster:dynamic", "kind": "ValueQualifier", "valueType": "xs:boolean", "value": "true" }],
  "extensions": [
    { "name": "faaster:hda:mode",      "value": "aggregate" },
    { "name": "faaster:hda:window",    "value": "15min"     },
    { "name": "faaster:hda:function",  "value": "mean"      },
    { "name": "faaster:hda:retention", "value": "5 years"   }
  ]
}
```

Variables with HDA policies automatically get virtual OPC UA nodes (`Value@1min`, `Value@1hour`, `Value@1day`) that expose the pre-aggregated data directly via standard OPC UA HDA — without requiring clients to know the underlying storage strategy.

### How it is stored

- **Every write is historized**: OPC UA client writes and extensions alike, including repeated
  values and bursts. The value's `SourceTimestamp` (when it was measured)
  is stored; without one, the server time is used.
- **Sample mode**: each level (`1min`, `5min`, `10min`, `15min`, `1hour`, `1day`, in any combination
  and order) is a TimescaleDB continuous aggregate computed **directly from the raw data**: `avg`,
  `max`, `min`, `stddev` and `count` are exact. The last, not yet materialized buckets are completed at
  query time (real-time aggregation). `Value@<level>` returns the bucket average as `Double`. The raw
  hypertable is compressed after 7 days.
- **Aggregate mode**: windows are aligned to the clock in UTC (a `15min` window closes at :00, :15,
  :30, :45). Each window is persisted right after it closes, as one row per window. A late sample of
  an already persisted window is merged into it (weighted mean, sum, max, min, or the latest sample
  for `last`). When the database is down, results are kept and retried on the next window. On
  shutdown the open window is persisted too, and merged with the rest of it after restart. The
  `Value` node returns the window values as `Double`, timestamped with the window start.
- **Retention**: `<n> <minute|hour|day|week|month|year>[s]` or `none` (no expiry). Defaults: raw
  30 days, `1min` 1 year, `1hour` 5 years, `1day` none; aggregate mode 5 years. Each level is
  refreshed from the last minutes/hours/days of raw data (`1day`: 4 days), so the raw retention
  (and the level's own retention) must be longer than that — the model is rejected otherwise.
  `faaster:hda:window` is required in aggregate mode.
- **Backends**: TimescaleDB, or SQLite on edge gateways (Raspberry Pi and similar) with no
  database server. SQLite keeps the same tables, policies and HistoryRead results: levels are
  tables filled by a materializer on the same refresh schedule (completed live at query time) and
  retention is an hourly `DELETE`. See [`docs/hda.md`](docs/hda.md#backends) for the differences.

### Changing a policy

The policy in the model is applied on every startup. Policies (refresh jobs and retention) are
recreated each time, which only touches TimescaleDB's job catalog. A level's view is only rebuilt
when it changes:

| Change in the model | What happens |
|---|---|
| Level unchanged | View and its data are kept (no cost) |
| Level added | View created, then the retained raw history is materialized in the background |
| Level removed | View and its aggregated history are dropped |
| Retention changed | Retention policy recreated; data already dropped is not recovered |
| `sample` ↔ `aggregate` | Each mode has its own table; the other mode's data is kept |
| Policy removed | Raw table kept, without retention (no expiry) |

Rebuilding a view costs one pass over the raw data still retained (e.g. 30 days at 1 Hz ≈ 2.6 M
rows per variable, typically seconds) and does not block startup: queries are correct meanwhile.
Aggregated history older than the raw retention cannot be rebuilt — that is why unchanged views are
never recreated.

---

## Getting Started

### Requirements

- Python 3.12+
- Docker (recommended for TimescaleDB)

### Installation

```bash
git clone https://github.com/open-aas/faaster.git
cd faaster
poetry install -G system
```

### Running the database

```bash
docker-compose -f docker-compose-dev.yaml up
```

### Basic usage

```bash
python server.py \
  -m models/my_asset.json \
  --host 0.0.0.0 \
  --port 4840
```

### With HDA (TimescaleDB)

```bash
python server.py \
  -m models/my_asset.json \
  --url-database postgresql://user:pass@localhost:5432 \
  --db-backend timescaledb \
  --db-name my_asset_001 \
  --port 4840
```

### With HDA on SQLite (edge)

```bash
python server.py -m models/my_asset.json --url-database sqlite:///var/lib/faaster/hda.db
```

Stop the server with Ctrl+C (SIGINT) or SIGTERM (`docker stop`): extensions are stopped and the HDA
writes pending samples and the open aggregate windows before exiting.

### Validate AAS model only (no server) (development)

```bash
python server.py -m models/my_asset.json --validate-only
```

### Running the tests

```bash
pytest tests/ --ignore=tests/interfaces   # tests/interfaces still imports the former core package
```

The HDA integration tests (`tests/integration/test_hda_*.py`) run against a real TimescaleDB: a
throwaway container (`timescale/timescaledb:latest-pg17`, or `FAASTER_TEST_TIMESCALE_IMAGE`) is
started with Docker, or an existing server is used with
`FAASTER_TEST_TIMESCALE_URL=postgresql://user:pass@host:5432`. Without either, they are skipped.
The SQLite tests need neither, and the contract tests (`test_hda_backends.py`) run on both backends.

---

## OPC UA Security

Faaster supports two security modes: **standalone** (self-signed certificate, no external dependencies) and **GDS-managed** (certificates issued and renewed by a Global Discovery Server). Both modes use the same PKI directory layout (OPC 10000-12 Annex F).

### PKI directory layout

```
pki/
├── own/
│   ├── certs/          ← server certificate (DER)
│   └── private/        ← private key (PEM, chmod 600)
├── trusted/
│   ├── certs/          ← trusted client/server certificates
│   └── crl/            ← CRLs from trusted issuers
├── issuers/
│   ├── certs/          ← CA chain certificates
│   └── crl/            ← CA CRLs
└── rejected/           ← untrusted client certificates (pending approval)
```

### Standalone mode

On first startup, Faaster generates a self-signed RSA-2048 certificate compatible with Basic256Sha256 (OPC 10000-7). On subsequent startups, the existing certificate is loaded from the PKI store.

```bash
python server.py \
  -m models/my_asset.json \
  --pki-dir ./pki \
  --security-policy basic256 \
  --security-mode sign-and-encrypt
```

To allow both secure and unauthenticated connections (useful for gradual migration):

```bash
python server.py -m models/my_asset.json \
  --pki-dir ./pki \
  --security-policy basic256 \
  --allow-anonymous
```

### Security policies

| CLI value   | OPC UA policy             | Notes                        |
|-------------|---------------------------|------------------------------|
| `basic256`  | Basic256Sha256            | Widely supported, recommended |
| `aes128`    | Aes128_Sha256_RsaOaep     | More efficient, newer clients |
| `aes256`    | Aes256_Sha256_RsaPss      | Strongest available           |

Multiple policies can be specified by repeating `--security-policy`. The `--security-mode` flag (`sign` or `sign-and-encrypt`, default) applies to all configured policies.

### Client certificate approval

When a client presents an untrusted certificate, the connection is rejected and the certificate is saved to `pki/rejected/` for review. To approve a client manually, move its certificate to `pki/trusted/certs/` and restart the server (or wait for the next trust store reload).

For development environments, use `--auto-accept-clients` to automatically approve any connecting client:

```bash
python server.py -m models/my_asset.json \
  --pki-dir ./pki \
  --security-policy basic256 \
  --auto-accept-clients
```

> **Warning:** `--auto-accept-clients` accepts any certificate without validation. Never use in production.

### Client connection workflow (UaExpert example)

1. Connect to the server without security to retrieve its certificate
2. Add the server certificate to your client's trusted store
3. Set the security policy to match (e.g. `Basic256Sha256 - Sign & Encrypt`)
4. Reconnect — the server will place your client certificate in `pki/rejected/`
5. Approve the client certificate (move to `pki/trusted/certs/` or use `--auto-accept-clients`)
6. Reconnect again — secure session established

---

## GDS Integration

Faaster can register itself with an OPC UA Global Discovery Server and delegate full certificate lifecycle management to it (OPC 10000-12 §6–7).

### Application registration (§6.4)

When `--gds-url` is provided, Faaster registers the server with the GDS on startup and keeps the registration alive with periodic `UpdateApplication` calls. On shutdown, `UnregisterApplication` is called automatically.

```bash
python server.py \
  -m models/my_asset.json \
  --pki-dir ./pki \
  --gds-url opc.tcp://gds-server:58810 \
  --gds-username admin \
  --gds-password secret \
  --renew-interval 3600
```

### Pull Certificate Management (§7.9)

When both `--pki-dir` and `--gds-url` are provided, Faaster performs the full Pull Management workflow automatically:

```
GetCertificateGroups     → lists available certificate groups
GetCertificateStatus     → checks if certificate renewal is needed
StartSigningRequest      → submits a CSR (key stays local, GDS signs it)
FinishRequest            → polls until the CA issues the signed certificate
GetTrustList             → retrieves the TrustList node from the GDS
read_trust_list          → reads TrustListDataType via FileType (OpenWithMasks)
CertificateStore.apply   → applies the trust list to the local PKI store
```

The private key is always generated locally and never sent to the GDS. Only the Certificate Signing Request (CSR) is transmitted.

Certificate renewal runs automatically every `--renew-interval` seconds. If the GDS reports that a certificate update is required (`GetCertificateStatus → true`), the renewal cycle starts immediately.

### GDS CLI reference

```
--application-uri URI   ApplicationUri of this instance (unique per twin; matches its certificate)
--gds-url URL           GDS endpoint (e.g. opc.tcp://gds:58810)
--gds-username NAME     GDS user with ApplicationSelfAdmin or DiscoveryAdmin role
--gds-password PASS     GDS password
--renew-interval SEC    Registration and certificate renewal interval (default: 60s)
```

---

## Asset Binding (AID + AIMC)

When the model contains an *Asset Interfaces Description* (AID, IDTA 02017) and an
*Asset Interfaces Mapping Configuration* (AIMC 2.x, IDTA 02027), Faaster binds the AAS
to the asset by itself — no extension script is needed for the I/O. Both submodels are
found by their `semanticId`, never by `idShort`.

The binding is **read only** (asset → AAS), as AID 1.2 covers only readable and monitoring
operations and AIMC 2.0 standardizes only interface (Source) → submodel (Sink) mappings.
Commands to the asset stay in [extensions](#writing-a-submodel-extension).

| AIMC mapping | Behaviour |
|---|---|
| Source = AID property, Sink = Property | Observable points become OPC UA monitored items (initial value included); others are polled at `PollingInterval` / `DefaultPollingInterval` |

Rules:

- **AID without AIMC binds nothing** (warning). Bindings are never inferred from names.
- **The binding owns the nodes it feeds:** a value written to such a node by another
  party is overwritten by the next reading from the asset.
- Mappings whose Sink points into an AID interface (AAS → asset) are skipped with a warning.
- Mappings with a Lua `Transformation`, AAS → AAS mappings and AIMC 1.x are not supported yet
  (skipped with a warning).

OPC UA points are resolved by the NodeId in `href` (`?id=ns=3;s=…`) or, when it is absent,
by `uav_browsePath` (relative to `Objects`). The driver reconnects on its own and re-subscribes
after an outage. Only the `nosec` security scheme is supported for now.

Other protocols are plugins, selected by the URI scheme of `EndpointMetadata/base`:

```toml
# pyproject.toml of the plugin package
[project.entry-points."faaster.bindings"]
"modbus+tcp" = "my_package.modbus:ModbusDriver"   # implements faaster.binding.IAssetDriver
```

Binding is on by default; `--no-asset-binding` disables it.

---

## Writing a Submodel Extension

Extensions are Python scripts placed in the `sources/` directory. Each script corresponds to a submodel, following the naming convention `{submodel_id_short_snake_case}.py`.

```python
# sources/condition_monitoring.py

import asyncio
from faaster.extensions.interfaces import ISubmodelExtension
from faaster.extensions.context import SubmodelContext


class ConditionMonitoring(ISubmodelExtension):

    def __init__(self, context: SubmodelContext) -> None:
        self._context = context
        self._task = None

    async def init(self) -> None:
        # resolve nodes from the AAS address space
        self._voltage = self._context.get_node(
            "Electrical/PhaseA/Voltage/Value"
        )
        # start background communication task
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _run(self) -> None:
        # your device protocol here (MQTT, Modbus, BLE, HTTP...)
        while True:
            value = await self._read_from_device()
            await self._context.address_space.set_value(
                node=self._voltage.node,
                value=value,
            )
            await asyncio.sleep(1)
```

---

## Model Compiler

`faaster-compile` (or `python -m faaster.compiler`) compiles an AAS model into a signed binary
model image for the C runtime on microcontrollers (ESP32-S3). It reuses Faaster's loader and
parser, so the image holds the same address space the Python server builds. It is separate from
`server.py` and starts no server.

```bash
faaster-compile keygen --private keys/faaster.pem --public keys/faaster.pub.pem
faaster-compile compile models/my_asset.json -o build/my_asset.faim --key keys/faaster.pem
faaster-compile dump build/my_asset.faim --pub keys/faaster.pub.pem
```

See [`docs/compiler-cli.md`](docs/compiler-cli.md) and
[`docs/model-image-format.md`](docs/model-image-format.md).

---

## CLI Reference

```
usage: server.py [-m MODELING_FILE] [options]

Modeling:
  -m, --modeling-file PATH      Path to the AAS V3 JSON modeling file (required)
  --aas_id_short                The IdShort of the AAS model
  --aas_id                      The Id of the AAS model, must be unique for each AAS
  --no-asset-binding            Do not bind the AAS to the asset through AID + AIMC

OPC UA Server:
  --host HOST                   Host address to bind (default: 0.0.0.0)
  --port PORT                   OPC UA server port (default: 4840)
  --server-discovery URL        OPC UA LDS URL for automatic registration
  --discovery-url URL           External URL advertised to the LDS
  --gds-url URL                 GDS URL for registration and certificate management
  --renew-interval SEC          LDS/GDS renewal interval in seconds (default: 60)

Security:
  --pki-dir PATH                PKI directory (OPC 10000-12 Annex F layout)
  --security-policy POLICY      Security policy: basic256 | aes128 | aes256
                                  basic256  →  Basic256Sha256
                                  aes128    →  Aes128_Sha256_RsaOaep
                                  aes256    →  Aes256_Sha256_RsaPss
                                Repeatable. Requires --pki-dir.
  --security-mode MODE          sign | sign-and-encrypt (default: sign-and-encrypt)
  --allow-anonymous             Keep a NoSecurity endpoint alongside secure ones
  --auto-accept-clients         Auto-trust any client certificate (dev only)
  --gds-username NAME           GDS username (ApplicationSelfAdmin role)
  --gds-password PASS           GDS password
  --cert-common-name CN         Certificate CN (default: --product-name)
  --cert-san-dns DNS            DNS SAN for the certificate (repeatable)
  --cert-san-ip IP              IP SAN for the certificate (repeatable)

Historical Data Access (HDA):
  --url-database URL            Time-series database connection URL
  --db-backend BACKEND          Database backend: timescaledb, sqlite (default: inferred)
  --db-name NAME                Database name (default: AAS idShort; not used by sqlite)

OPC UA Server Identity:
  --product-uri URI             Product URI exposed in BuildInfo
  --manufacturer-name NAME      Manufacturer name exposed in BuildInfo
  --product-name NAME           Product name exposed in BuildInfo
  --software-version VERSION    Software version (default: package version)
  --build-number NUMBER         Build number (default: 1)
  --build-date DATETIME         Build date in ISO 8601 (default: startup time)

Diagnostics:
  --debug                       Enable debug logging
  --log-file PATH               Write logs to file
  --validate-only               Validate AAS model and exit
```

---

## Comparison with Existing Implementations

| Feature                    | AASX Server | Eclipse BaSyx | FA³ST | NOVAAS | **Faaster** |
|----------------------------|:-----------:|:-------------:|:-----:|:------:|:-----------:|
| OPC UA as API              | ✅          | ❌            | ✅    | ❌     | ✅          |
| Integrated HDA             | ❌          | ❌            | ❌    | ❌     | ✅          |
| Automatic JSON parser      | ❌          | ❌            | ✅    | ❌     | ✅          |
| Policy-driven HDA          | ❌          | ❌            | ❌    | ❌     | ✅          |
| Extension via script       | ❌          | Partial       | Partial | ❌   | ✅          |
| Edge execution             | ✅          | Partial       | ✅    | ✅     | ✅          |

---

## Validated Use Cases

### Energy Monitoring of a Three-Phase Motor

The framework was validated in an industrial scenario involving energy monitoring of a fan-coil unit using a custom acquisition board based on ESP32 + ADE9000, capable of measuring three-phase electrical quantities. The board operates as an MQTT beacon, publishing measurements periodically. Through the extension layer, each MQTT message is mapped to the corresponding OPC UA node in the `ConditionMonitoring` submodel.

The validation confirmed:
- Correct OPC UA address space generation from the AASX model
- Continuous historical data storage and real-time retrieval via HDA
- Automatic detection of AASd-122 constraint violations in the official IDTA dataset

### Automatic Detection of AAS Non-Conformities

During validation with AAS models from the official IDTA dataset, Faaster automatically identified non-conformities related to constraints defined in the AAS V3 metamodel specification. The most recurrent was a violation of **Constraint AASd-122**, which determines that for `ExternalReference` types, the first key must belong to `GenericGloballyIdentifiables`. This inconsistency indicates that part of the official dataset was elaborated based on earlier versions of the metamodel (V2.0).

---

## Project Structure

```
faaster/
├── aas_metamodel/       — AAS V3 metamodel Pydantic models + validators
├── binding/             — Asset binding from AID (IDTA 02017) + AIMC (IDTA 02027)
│   ├── model.py         — reads AID/AIMC from the AAS document
│   ├── binder.py        — AssetBinder: read-only asset → AAS mappings
│   └── drivers/         — IAssetDriver, OPC UA client driver, entry-point plugins
├── cli/                 — CLI argument parsing
├── compiler/            — model compiler: AAS model → signed binary image for the C runtime (little-faaster)
├── extensions/          — Extension loader, context and interfaces
├── gds/                 — GDS client, registration manager, certificate client
│   ├── client.py        — GDSClient: DirectoryType methods (§6.5)
│   ├── certificate_client.py  — GDSCertificateClient: Pull Management methods (§7.9)
│   ├── manager.py       — GDSRegistrationManager: registration lifecycle
│   └── models.py        — ApplicationRecord dataclass
├── hda/                 — HDA manager, storage, policies and factory
├── infra/               — asyncua server and address space implementations
├── interfaces/          — IOPCUAServer, IAddressSpace, INode, IDatabase, types
├── loader/              — AAS file loaders (JSON, XML, AASX)
├── log/                 — structlog configuration
├── parser/              — AAS parser, element creators, node registry
├── security/            — PKI store, certificate management, server security
│   ├── certificate_store.py   — CertificateStore: PKI directory (Annex F)
│   ├── certificate_manager.py — CertificateManager: Pull Management workflow
│   ├── crypto_utils.py        — RSA key/cert generation, CSR, thumbprint
│   └── server_security.py     — Security policy mapping, TrustStore, auto-accept
├── validation/          — model and extension validation report (`--validate-only`)
├── asset_administration_shell.py  — dependency container
models/                  — place your AAS JSON models here
sources/                 — place your submodel extension scripts or packages here
server.py                — entry point
```

---

## Roadmap

- [ ] Semantic mapping based on OPC UA ObjectTypes and Interfaces (Braunisch et al., 2025)
- [x] Declarative asset binding from AID (IDTA 02017) + AIMC (IDTA 02027), OPC UA driver
- [ ] AIMC Lua transformations, AAS → AAS mappings and secure (`uav_channelsec`) asset connections
- [ ] Further asset drivers (Modbus, MQTT) as `faaster.bindings` plugins
- [ ] OPC UA events based on `Range` and `BasicEventElement` metamodel elements
- [ ] Machine Learning integration at the edge for anomaly detection in historized variables
- [x] OPC UA security with X.509 certificates (standalone PKI + GDS Pull Management)
- [x] Global Discovery Server integration (OPC UA Part 12 §6–7)
- [ ] Horizontal scaling of Faaster instances in distributed industrial environments
- [ ] MongoDB HDA backend

---

## Contributing

Contributions are welcome. Please open an issue or submit a pull request on [GitHub](https://github.com/open-aas/faaster).

---

## License

Apache License 2.0 — see [LICENSE](LICENSE) for details.

Copyright 2026 Open AAS Contributors