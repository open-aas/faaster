# Known gaps

Features not yet implemented. Checked against `develop` at v1.0.0a5; the README matches the code.

## Not implemented

- `--db-backend mongodb` raises `NotImplementedError`.
- `--url-amqp` is parsed but not used.
- `tests/interfaces/` imports the legacy `core` module and does not run.
