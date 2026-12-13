# Backlog

## Next

- [ ] SQLite HDA backend so the history can run at the edge (alongside TimescaleDB)
  - [x] Part 0: decouple the storage from TimescaleDB (`faaster/hda/naming.py`, rename `TimescaleHDAStorage` to `HDAStorage`), no behaviour change
  - [x] Part 1: `SqliteDatabase` raw tables (stdlib `sqlite3`, one dedicated thread, WAL), `--db-backend sqlite --db-url <path>`, storage tests run on both backends
  - [x] Part 2: sample mode: per-level tables (avg/max/min/sum/sum2/n), incremental materializer, live open bucket, `faaster_aggregates` reconciliation (drop/backfill)
  - [ ] Part 3: aggregate mode: `insert_aggregate` upsert with the Timescale merge rules, `query_aggregate`
  - [ ] Part 4: retention (periodic DELETE), docs (`docs/hda.md`, README, CLI) and vault
- [x] Fix the README: Python 3.12+, `faaster:dynamic` instead of `VARIABLE`, AAS V3.2, `compiler/` and `validation/` in the structure, Model Compiler section
- [ ] Security (release v1.0.0a5 audit, risk accepted for the release, unverified candidates):
  - [ ] `compiler keygen` writes the unencrypted private key with the umask before the chmod (permission window)
  - [ ] `compiler dump` prints raw control bytes of an unverified image, which can spoof the `signature: valid` line in a terminal
  - [ ] A crafted 216-byte image makes the Python reader loop up to 2^32 times (`_Image.value()` count from the file)
  - [ ] An out-of-range asset value through the binding makes reads of the bound node fail with `BadInternalError`
  - [ ] Finish the audit: server surface (h3-server) not reviewed (`security/release-v1.0.0a5-2026-11-24/`)
- [x] Model compiler (WP1, ESP32-S3 port): `faaster/compiler/` turns an AAS model into a signed binary image
  - [x] Part 1: `RecordingAddressSpace`, `ModelGraph` (with text dump) and `diff` against the asyncua server
    - [x] Coverage fixture `tests/json-models/compiler-coverage.json` in the diff test: Range, Blob, RelationshipElement, BasicEventElement, SubmodelElementList, ReferenceElement (only in gitignored `models/` today) and a dynamic Property with a `faaster:hda:*` policy (virtual `Value@level` nodes)
  - [x] Part 2: image format v1 (writer/reader, operation binding signature), round-trip tests, `docs/model-image-format.md`
  - [x] Part 3: ECDSA P-256 signing, CLI (`dump` subcommand, `--dry-run` prints the output without writing the binary), docs and vault
    - [x] Signature as a 64-byte trailer after the image (format v1 unchanged); firmware rejects unsigned images in production
    - [x] Separate CLI `python -m faaster.compiler` (`compile`, `dump`, `keygen`), not a `server.py` option
- [x] Make the compiler CLI discoverable: note in `docs/cli.md` and a `faaster-compile` console script
- [x] Bring the metamodel validator from AAS V3.0 to V3.2 (12 gaps from the spec change notes)
  - [x] Fields/enums: AssetKind Role/Batch, AdministrativeInformation createdAt/updatedAt, optional Entity/entityType and RelationshipElement first/second, DateTimeUtc lastUpdate, mandatory EmbeddedDataSpecification/dataSpecification, Identifier (2048) and ContentType (128) lengths
  - [x] Constraints: AASd-021 (unique Qualifier/type), AASd-137, AASd-138, AASd-129 OperationVariable exception; drop stale AASd-090/AASd-120 text
- [ ] Use the AID (Asset Interfaces Description) and AIMC (Asset Interfaces Mapping Configuration) submodels to bind variables to the asset's data sources (today Faaster does not read them)
  - [x] Port the October binding work onto develop, without the HTTP/REST API: MethodBinder async fix (a6fc9f1), live address-space access (a299921), AID/AIMC binder with OPC UA driver (d69a228)
  - [x] Read-only binding (asset → AAS only): AID 1.2 covers only readable/monitoring operations; reverse AIMC mappings are ignored with a warning
  - [ ] Asset drivers for MQTT, Modbus TCP and HTTP
- [x] Cut release v1.0.0a5 with the read-only AID/AIMC binding and the OPC UA driver (MQTT/Modbus/HTTP drivers left for a later release)
- [ ] Parser quirk: some BrowseNames are passed as a str Enum (e.g. `KeyTypes.SUBMODEL`); OPC UA sends the value (`Submodel`), but Python-side paths and logs show the Enum name (found by the image round trip)
- [ ] Possible bug: `AddressSpaceAdapter._to_ua_argument` (`faaster/infra/address_space.py:63`) sets `ua.Argument.DataType` to a bare int instead of a `NodeId`; clients reading a method's `InputArguments`/`OutputArguments` may fail to decode it (found by the compiler diff)

## Done

- [x] Document the project: `docs/` guides (architecture, mapping, extensions, HDA, security, CLI, development)
- [x] Document the project: Obsidian vault (`obsidian-vault/`) with a repeatable generator (`scripts/build_vault.py`)
- [x] Update the documentation to the `dev` branch code (new creators, `faaster:dynamic`, validation, FaasterRuntime, new CLI options)
