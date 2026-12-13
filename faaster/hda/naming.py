"""Backend-neutral names of a historized node: its index and its table name."""
import hashlib


def build_index(submodel_id: str, path: str) -> str:
    return f"{submodel_id}::{path}"


def build_table_name(index: str) -> str:
    return hashlib.md5(index.encode()).hexdigest()
