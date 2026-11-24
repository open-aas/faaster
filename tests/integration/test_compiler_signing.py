"""Model image signature (64-byte ECDSA P-256 trailer) and the compiler CLI."""
import pytest

from faaster.compiler import ModelGraph
from faaster.compiler.__main__ import main
from faaster.compiler.image_format import SIGNATURE_SIZE
from faaster.compiler.reader import ImageError, read_image
from faaster.compiler.signing import (
    generate_key, load_private_key, load_public_key, private_pem, public_pem, sign_image,
    verify_image,
)
from faaster.compiler.writer import write_image

from .test_compiler_diff import CORPUS

MODEL = CORPUS[-1]


@pytest.fixture(scope="module")
def image():
    import asyncio
    graph = asyncio.run(ModelGraph.compile(str(MODEL)))
    return write_image(graph, "coverage", MODEL.read_bytes())


def test_sign_and_verify(image):
    key = generate_key()
    signed = sign_image(image, key)
    assert len(signed) == len(image) + SIGNATURE_SIZE
    assert signed[:len(image)] == image  # format v1 bytes unchanged
    assert verify_image(signed, key.public_key())
    assert not verify_image(signed, generate_key().public_key())
    assert not verify_image(image, key.public_key())  # unsigned

    info, _ = read_image(signed)
    assert info.size == len(image)
    assert info.signature == signed[-SIGNATURE_SIZE:]
    assert read_image(image)[0].signature is None

    with pytest.raises(ValueError, match="already signed"):
        sign_image(signed, key)


def test_tampering_breaks_the_signature(image):
    key = generate_key()
    signed = bytearray(sign_image(image, key))
    signed[-1] ^= 0xFF  # signature byte
    assert not verify_image(bytes(signed), key.public_key())
    signed[-1] ^= 0xFF
    signed[100] ^= 0xFF  # image byte: CRC and signature both fail
    assert not verify_image(bytes(signed), key.public_key())
    with pytest.raises(ImageError, match="CRC32"):
        read_image(bytes(signed))
    # a truncated trailer is neither signed nor unsigned
    with pytest.raises(ImageError, match="Size"):
        read_image(bytes(signed[:-1]))


def test_key_pem_round_trip():
    key = generate_key()
    loaded = load_private_key(private_pem(key))
    assert public_pem(loaded.public_key()) == public_pem(key.public_key())
    assert public_pem(load_public_key(public_pem(key.public_key()))) == public_pem(key.public_key())


def test_rejects_other_curves():
    from cryptography.hazmat.primitives.asymmetric import ec
    other = ec.generate_private_key(ec.SECP384R1())
    with pytest.raises(ValueError, match="P-256"):
        load_private_key(private_pem(other))


@pytest.fixture
def cli_logging():
    import structlog
    yield
    structlog.reset_defaults()  # main() reconfigures structlog globally


def test_cli(tmp_path, capsys, cli_logging):
    priv, pub = tmp_path / "k.pem", tmp_path / "k.pub.pem"
    out = tmp_path / "m.faim"
    assert main(["keygen", "--private", str(priv), "--public", str(pub)]) == 0
    assert main(["keygen", "--private", str(priv), "--public", str(pub)]) == 1  # no overwrite

    assert main(["compile", str(MODEL), "--dry-run", "-o", str(out)]) == 0
    assert not out.exists()

    assert main(["compile", str(MODEL), "--key", str(priv), "-o", str(out)]) == 0
    capsys.readouterr()
    assert main(["dump", str(out), "--pub", str(pub)]) == 0
    stdout = capsys.readouterr().out
    assert f"model id:   {MODEL.stem}" in stdout
    assert "signature:  valid" in stdout

    other_pub = tmp_path / "o.pub.pem"
    assert main(["keygen", "--private", str(tmp_path / "o.pem"), "--public", str(other_pub)]) == 0
    assert main(["dump", str(out), "--pub", str(other_pub)]) == 1

    unsigned = tmp_path / "u.faim"
    assert main(["compile", str(MODEL), "--model-id", "x", "-o", str(unsigned)]) == 0
    assert "unsigned" in capsys.readouterr().err
    assert main(["dump", str(unsigned), "--pub", str(pub)]) == 1

    unsigned.write_bytes(b"junk")
    assert main(["dump", str(unsigned)]) == 1
