# Backlog

## Next

- [ ] Model compiler (WP1, ESP32-S3 port): `faaster/compiler/` turns an AAS model into a signed binary image
  - [x] Part 1: `RecordingAddressSpace`, `ModelGraph` (with text dump) and `diff` against the asyncua server
    - [x] Coverage fixture `tests/json-models/compiler-coverage.json` in the diff test: Range, Blob, RelationshipElement, BasicEventElement, SubmodelElementList, ReferenceElement (only in gitignored `models/` today) and a dynamic Property with a `faaster:hda:*` policy (virtual `Value@level` nodes)
  - [x] Part 2: image format v1 (writer/reader, operation binding signature), round-trip tests, `docs/model-image-format.md`
  - [ ] Part 3: ECDSA P-256 signing, CLI (`dump` subcommand, `--dry-run` prints the output without writing the binary), docs and vault
- [ ] Parser quirk: some BrowseNames are passed as a str Enum (e.g. `KeyTypes.SUBMODEL`); OPC UA sends the value (`Submodel`), but Python-side paths and logs show the Enum name (found by the image round trip)
- [ ] Possible bug: `AddressSpaceAdapter._to_ua_argument` (`faaster/infra/address_space.py:63`) sets `ua.Argument.DataType` to a bare int instead of a `NodeId`; clients reading a method's `InputArguments`/`OutputArguments` may fail to decode it (found by the compiler diff)

## Done

- [x] Document the project: `docs/` guides (architecture, mapping, extensions, HDA, security, CLI, development)
- [x] Document the project: Obsidian vault (`obsidian-vault/`) with a repeatable generator (`scripts/build_vault.py`)
- [x] Update the documentation to the `dev` branch code (new creators, `faaster:dynamic`, validation, FaasterRuntime, new CLI options)
