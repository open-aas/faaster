"""Model compiler CLI: ``python -m faaster.compiler {compile,dump,keygen}``.

stdout carries only the command's output; logs go to stderr (warnings and up unless -v).
"""
import argparse
import asyncio
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import List, Optional

import structlog

from faaster.log.log import configure_logging

from .graph import ModelGraph
from .reader import ImageError, ImageInfo, read_image
from .signing import (
    generate_key, load_private_key, load_public_key, private_pem, public_pem, sign_image,
    verify_image,
)
from .writer import write_image


def _summary(info: ImageInfo, graph: ModelGraph, total: int) -> str:
    classes = Counter(node.node_class.name.lower() for node in graph.nodes)
    lines = [
        f"model id:   {info.model_id}",
        f"format:     v{info.version}, {info.size} bytes"
        + (f" + {len(info.signature)}-byte signature" if info.signature else " (unsigned)"),
        f"total:      {total} bytes",
        f"crc32:      {info.crc32:08x}",
        f"source:     sha256 {info.source_sha256.hex()}",
        f"nodes:      {len(graph.nodes)} ("
        + ", ".join(f"{n} {c}" for c, n in sorted(classes.items())) + ")",
        f"hda:        {len(graph.hda)} entries, {len({id(e.policy) for e in graph.hda if e.policy})}"
        " policies",
        f"bindings:   {len(graph.bindings)}",
    ]
    lines += [f"  {b.submodel}/{b.operation} -> node {b.node}" for b in graph.bindings]
    return "\n".join(lines)


def _compile(args: argparse.Namespace) -> int:
    source_path = Path(args.model)
    graph = asyncio.run(ModelGraph.compile(str(source_path)))
    model_id = args.model_id or source_path.stem
    image = write_image(graph, model_id, source_path.read_bytes())
    if args.key:
        image = sign_image(image, load_private_key(Path(args.key).read_bytes()))
    elif not args.dry_run:
        print("warning: unsigned image; production firmware rejects it", file=sys.stderr)
    info, back = read_image(image)  # also checks the writer output
    print(_summary(info, back, len(image)))
    if args.dry_run:
        return 0
    output = Path(args.output or source_path.with_suffix(".faim").name)
    output.write_bytes(image)
    print(f"written:    {output}")
    return 0


def _dump(args: argparse.Namespace) -> int:
    image = Path(args.image).read_bytes()
    info, graph = read_image(image)
    print(_summary(info, graph, len(image)))
    status = 0
    if args.pub:
        valid = verify_image(image, load_public_key(Path(args.pub).read_bytes()))
        print(f"signature:  {'valid' if valid else 'INVALID' if info.signature else 'missing'}")
        status = 0 if valid else 1
    if args.tree:
        print(graph.render())
    return status


def _keygen(args: argparse.Namespace) -> int:
    private, public = Path(args.private), Path(args.public)
    if private.exists() and not args.force:
        print(f"error: {private} exists (use --force)", file=sys.stderr)
        return 1
    key = generate_key()
    private.write_bytes(private_pem(key))
    private.chmod(0o600)
    public.write_bytes(public_pem(key.public_key()))
    print(f"private key: {private}\npublic key:  {public}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m faaster.compiler", description="Faaster model image compiler"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="show parser logs on stderr")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("compile", help="compile an AAS model into a model image")
    p.add_argument("model", help="AAS model (.json, .xml, .aasx)")
    p.add_argument("-o", "--output", help="image file (default: <model stem>.faim)")
    p.add_argument("--key", help="ECDSA P-256 private key (PEM) to sign the image")
    p.add_argument("--model-id", help="model id stored in the image (default: model file stem)")
    p.add_argument("--dry-run", action="store_true", help="print the summary, write nothing")
    p.set_defaults(func=_compile)

    p = sub.add_parser("dump", help="check and describe a model image")
    p.add_argument("image")
    p.add_argument("--pub", help="ECDSA P-256 public key (PEM) to verify the signature")
    p.add_argument("--tree", action="store_true", help="also print the node tree")
    p.set_defaults(func=_dump)

    p = sub.add_parser("keygen", help="create an ECDSA P-256 signing key pair")
    p.add_argument("--private", default="faaster-signing.pem")
    p.add_argument("--public", default="faaster-signing.pub.pem")
    p.add_argument("--force", action="store_true", help="overwrite an existing private key")
    p.set_defaults(func=_keygen)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    configure_logging(stream=sys.stderr)
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(
        logging.DEBUG if args.verbose else logging.WARNING
    ))
    try:
        return args.func(args)
    except (ImageError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
