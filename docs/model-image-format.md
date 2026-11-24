# Model image format, v1

The model compiler (`faaster/compiler/`) turns an AAS V3 model into a binary **model image**
that the C runtime (open62541 on ESP32-S3) maps straight from a flash partition. The image
holds the compiled `ModelGraph`: the OPC UA nodes, the HDA entries and policies, and the
operation bindings.

- Writer: `faaster/compiler/writer.py` — `write_image(graph, model_id, source) -> bytes`
- Reader: `faaster/compiler/reader.py` — `read_image(image) -> (ImageInfo, ModelGraph)`
- Layout constants: `faaster/compiler/image_format.py` (change it together with this file)
- Signature: `faaster/compiler/signing.py` — `sign_image`, `verify_image`, key helpers
- CLI: `python -m faaster.compiler` ([compiler CLI](compiler-cli.md))
- Tests: `tests/integration/test_compiler_image.py`, `tests/integration/test_compiler_signing.py`

## Conventions

- All integers are little-endian. Records are fixed size and packed (no implicit padding).
- Every section starts 4-byte aligned; values in the VALUES section start 4-byte aligned.
  The C loader reads 8-byte fields with `memcpy`, so no 8-byte alignment is promised.
- **String id**: index into the STRINGS table. `0xFFFFFFFF` (`NO_STRING`) is a None string.
- **Node index**: 1-based position in the NODES section. `0` is the OPC UA `Objects` folder
  (ns=0;i=85), which is not stored. The node index is also the numeric NodeId (`ns=1;i=<n>`).
- `0xFFFFFFFF` (`NO_INDEX`) means "none" in value, policy and sample-interval fields.
- Writing is deterministic: the same graph, model id and source give the same bytes.

## Header (64 bytes)

| Offset | Type | Field |
|---|---|---|
| 0 | char[4] | magic `FAIM` |
| 4 | u16 | format version (`1`) |
| 6 | u16 | header size (`64`) |
| 8 | u32 | image size in bytes (without the signature trailer) |
| 12 | u32 | CRC32 (zlib / ISO-HDLC) of the whole image with this field set to 0 |
| 16 | u16 | section count |
| 18 | u16 | reserved |
| 20 | u32 | model id (string id) |
| 24 | u8[32] | SHA-256 of the source AAS file |
| 56 | u8[8] | reserved |

The section directory follows the header: one 16-byte entry per section.

| Type | Field |
|---|---|
| u16 | kind (table below) |
| u16 | reserved |
| u32 | offset from the start of the image |
| u32 | size in bytes |
| u32 | record count |

| Kind | Section | Count |
|---|---|---|
| 1 | STRINGS | strings |
| 2 | NODES | nodes |
| 3 | VALUES | 0 (addressed by offset) |
| 4 | HDA | HDA entries |
| 5 | POLICIES | distinct policies |
| 6 | BINDINGS | operation bindings |

A loader rejects an image whose magic, version, header size, image size or CRC does not match,
or that lacks one of the six sections.

## STRINGS

`count` u32 offsets (relative to the end of the offset table), then the NUL-terminated UTF-8
strings. Strings are deduplicated; ids follow first use. A str Enum is stored as its value.

## NODES (36 bytes per node)

Nodes are in creation order, so a parent always precedes its children.

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | parent node index (0 = Objects) |
| 4 | u32 | BrowseName (string id; namespace 1) |
| 8 | u32 | value: offset into VALUES, or `NO_INDEX` |
| 12 | u32 | DisplayName text (string id) |
| 16 | u32 | DisplayName locale (string id) |
| 20 | u32 | Description text (string id) |
| 24 | u32 | Description locale (string id) |
| 28 | u8 | NodeClass: 1 Object, 2 Variable, 4 Method (OPC UA values) |
| 29 | u8 | type definition: 0 none, 1 FolderType, 2 BaseObjectType, 3 PropertyType, 4 BaseDataVariableType |
| 30 | u8 | reference from the parent: 1 Organizes, 2 HasComponent, 3 HasProperty |
| 31 | i8 | ValueRank (variables; 0 otherwise) |
| 32 | u16 | DataType: numeric id of the ns=0 DataType node (variables; 0 otherwise) |
| 34 | u8 | flags: `0x01` writable (CurrentWrite), `0x02` property |
| 35 | u8 | reserved |

When both DisplayName fields are `NO_STRING`, the node has no explicit DisplayName and the
runtime uses the BrowseName (asyncua default); the same applies to the Description.

The reference type follows asyncua: a property gets HasProperty; an object whose parent is a
FolderType gets Organizes; everything else gets HasComponent.

DataType ids: Null 0, Boolean 1, Int16 4, UInt16 5, Int32 6, UInt32 7, Int64 8, UInt64 9,
Float 10, Double 11, String 12, DateTime 13, ByteString 15, LocalizedText 21, Argument 296.

The InputArguments / OutputArguments properties of a method are ordinary variable nodes
(DataType Argument, ValueRank 0) whose value is an array of ARGUMENT.

## VALUES

Each value starts 4-byte aligned with a 4-byte head:

| Type | Field |
|---|---|
| u8 | tag (table below) |
| u8 | flags: `0x01` array |
| u16 | reserved |

An array then has a u32 element count followed by the elements back to back (an empty list is
an array of NULL with count 0). A scalar is followed by a single element.

| Tag | Name | Element |
|---|---|---|
| 0 | NULL | nothing |
| 1 | BOOLEAN | u8 |
| 2 | INT64 | i64 (any integer value; the node DataType tells the declared width) |
| 3 | DOUBLE | f64 |
| 4 | STRING | u32 string id (str Enums are stored as their value) |
| 5 | BYTES | u32 length, then the bytes |
| 6 | DATETIME | i64 OPC UA ticks (100 ns since 1601-01-01 UTC; naive datetimes are taken as UTC) |
| 7 | LOCALIZED_TEXT | u32 text, u32 locale (string ids) |
| 8 | ARGUMENT | u32 name, u16 DataType id, u16 reserved, i32 ValueRank, u32 description, u32 dims count, u32 dims[count] |

## HDA (24 bytes per entry)

| Type | Field |
|---|---|
| u32 | node index |
| u32 | path relative to the submodel (string id) |
| u32 | submodel id (string id) |
| u32 | storage table name (string id) |
| u32 | policy index, or `NO_INDEX` (virtual levels have no policy) |
| u8 | level code |
| u8[3] | reserved |

Level codes: 0 raw, 1 1min, 2 5min, 3 10min, 4 15min, 5 1hour, 6 1day.

## POLICIES (48 bytes per policy)

Policies are deduplicated by their encoded bytes. The device identifies a policy by hashing
its record, so there is no explicit hash field.

| Type | Field |
|---|---|
| u8 | mode: 0 sample, 1 aggregate |
| u8 | function: 0 mean, 1 sum, 2 max, 3 min, 4 last |
| u8 | window level code, or `0xFF` none |
| u8 | level count (at most 6) |
| u8[6] | level codes, in order |
| u8[2] | reserved |
| u32 | sample interval in seconds, or `NO_INDEX` |
| u32 | retention of the aggregate rows (string id; `NO_STRING` = never expires) |
| u32[7] | retention per level code (string id; `NO_STRING` = never expires; `0xFFFFFFFE` = no retention key for that level) |

## BINDINGS (20 bytes per binding)

| Type | Field |
|---|---|
| u32 | submodel idShort (string id) |
| u32 | operation idShort (string id) |
| u32 | method node index |
| u8[8] | signature |

The firmware binds a C handler by submodel idShort plus operation idShort (same key as the
Python extensions). The **signature** is the first 8 bytes of SHA-256 over the canonical text

```
in:<arg>;<arg>...|out:<arg>;<arg>...      <arg> = <DataType id>,<ValueRank>,<dim>.<dim>...
```

e.g. `in:11,-1,;12,1,2|out:1,-1,`. Argument names and descriptions are left out, so renaming
or documenting an argument keeps the binding valid; changing a type, rank or dimension does not.

Runtime rules:

- An operation without a C handler returns an empty result with a warning (Python parity).
- A handler whose signature differs from the image's is not bound; only that binding is
  refused, the rest of the image loads.
- A model OTA only rebinds handlers the firmware already has; new handler logic needs a
  firmware OTA.

## Signature (64-byte trailer)

A signed image is the format v1 image followed by 64 bytes: an ECDSA P-256 signature over
SHA-256 of all the image bytes (offset 0 up to the header's image size), stored raw as `r || s`,
32 bytes each, big-endian. The header does not change; the size field excludes the trailer and
the CRC32 covers only the image, so a loader tells the two cases apart by length:

- `length == image size` — unsigned;
- `length == image size + 64` — signed;
- anything else — rejected.

Firmware rules:

- A production build holds the public key and loads only signed images whose signature
  verifies; an unsigned or badly signed image is rejected as a whole.
- A development build may accept unsigned images.
- The CRC32 is checked too; it catches flash corruption before the (slower) signature check.

Keys are standard PEM: PKCS#8 private key, SubjectPublicKeyInfo public key
(`python -m faaster.compiler keygen`, or the openssl commands in the [CLI guide](compiler-cli.md)).
