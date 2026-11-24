# Compiler CLI

`python -m faaster.compiler` compiles an AAS model into a [model image](model-image-format.md)
for the C runtime, checks an image and creates signing keys. It is separate from `server.py`:
nothing here starts an OPC UA server or touches a database.

stdout carries only the command output. Parser logs go to stderr, warnings and up; `-v` shows
all of them. Exit code 0 on success, 1 on an error (bad image, bad key, failed signature check).

```bash
python -m faaster.compiler [-v] {compile,dump,keygen} ...
```

`poetry install` also installs it as the `faaster-compile` command (same arguments); the examples
below use the module form, which works without installing the project.

## Typical flow

```bash
# once: create the signing key pair (keep the private key out of the repository)
python -m faaster.compiler keygen --private keys/faaster.pem --public keys/faaster.pub.pem

# check what the model compiles to, without writing anything
python -m faaster.compiler compile models/my_asset.json --dry-run

# build the signed image
python -m faaster.compiler compile models/my_asset.json -o build/my_asset.faim --key keys/faaster.pem

# check it before flashing
python -m faaster.compiler dump build/my_asset.faim --pub keys/faaster.pub.pem
```

## compile

```bash
python -m faaster.compiler compile MODEL [-o OUTPUT] [--key PEM] [--model-id ID] [--dry-run]
```

| Option | Meaning |
|---|---|
| `MODEL` | AAS model file (`.json`, `.xml`, `.aasx`) |
| `-o`, `--output` | Image file; default `<model stem>.faim` in the current directory |
| `--key` | ECDSA P-256 private key (PEM) to sign the image |
| `--model-id` | Model id stored in the image; default the model file stem |
| `--dry-run` | Compile and print the summary; write nothing |

Without `--key` the image is unsigned and a warning goes to stderr: production firmware rejects
it, a development build accepts it. The written image is read back and checked before the
summary is printed.

Summary example:

```
model id:   compiler-coverage
format:     v1, 4552 bytes + 64-byte signature
total:      4616 bytes
crc32:      1158b008
source:     sha256 eae8bb40...
nodes:      73 (15 object, 58 variable)
hda:        4 entries, 1 policies
bindings:   0
written:    cov.faim
```

## dump

```bash
python -m faaster.compiler dump IMAGE [--pub PEM] [--tree]
```

Checks magic, version, size and CRC32 and prints the same summary, plus one line per operation
binding (`<submodel>/<operation> -> node <n>`).

| Option | Meaning |
|---|---|
| `--pub` | Public key (PEM): prints `signature: valid`, `INVALID` or `missing`; exit 1 unless valid |
| `--tree` | Also prints the node tree (the same text as the compiler diff) |

## keygen

```bash
python -m faaster.compiler keygen [--private PEM] [--public PEM] [--force]
```

Writes an ECDSA P-256 key pair: the private key as unencrypted PKCS#8 PEM (mode `0600`) and the
public key as SubjectPublicKeyInfo PEM. Defaults: `faaster-signing.pem` and
`faaster-signing.pub.pem`. An existing private key is not overwritten without `--force`.

The same keys with openssl:

```bash
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out faaster-signing.pem
openssl pkey -in faaster-signing.pem -pubout -out faaster-signing.pub.pem
```

The firmware embeds the public key; the private key stays with whoever builds the images.
