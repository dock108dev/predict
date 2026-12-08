"""Authenticate and restore a Predict streaming CMS database backup off-host."""

import argparse
from io import BytesIO
import os
from pathlib import Path
import tempfile

from cryptography import x509
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


AUTH_ENVELOPED_DATA = bytes.fromhex("060b2a864886f70d0109100117")
CMS_DATA = bytes.fromhex("06092a864886f70d010701")
AES_256_GCM = bytes.fromhex("060960864801650304012e")
RSA_OAEP_SHA256 = bytes.fromhex(
    "06092a864886f70d010107302ba00d300b0609608648016503040201"
    "a11a301806092a864886f70d010108300b0609608648016503040201"
)
END = b"\x00\x00"


def _read(source, size):
    value = source.read(size)
    if len(value) != size:
        raise ValueError("Truncated backup envelope")
    return value


def _expect(source, expected):
    if _read(source, len(expected)) != expected:
        raise ValueError("Unexpected backup envelope field")


def _value(source, tag=None, *, limit):
    if tag is not None:
        _expect(source, tag)
    length = _read(source, 1)[0]
    if length >= 128:
        width = length - 128
        if not 1 <= width <= 4:
            raise ValueError("Unexpected backup envelope length")
        length = int.from_bytes(_read(source, width), "big")
    if length > limit:
        raise ValueError("Backup envelope field exceeds its expected size")
    return _read(source, length)


def _recipient_key(source, certificate, private_key):
    recipients = BytesIO(_value(source, b"\x31", limit=65536))
    recipient = BytesIO(_value(recipients, b"\x30", limit=65536))
    _expect(recipient, b"\x02\x01\x00")
    identity = BytesIO(_value(recipient, b"\x30", limit=65536))
    _expect(identity, certificate.issuer.public_bytes())
    serial = _value(identity, b"\x02", limit=21)
    if int.from_bytes(serial, "big") != certificate.serial_number or identity.read(1):
        raise ValueError("Backup recipient does not match the recovery certificate")
    if _value(recipient, b"\x30", limit=256) != RSA_OAEP_SHA256:
        raise ValueError("Unsupported backup recipient algorithm")
    wrapped = _value(recipient, b"\x04", limit=8192)
    if recipient.read(1) or recipients.read(1):
        raise ValueError("Unexpected backup recipients")
    key = private_key.decrypt(wrapped, padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None,
    ))
    if len(key) != 32:
        raise ValueError("Backup has an invalid AES-256 key")
    return key


def _decrypt_stream(source, output, certificate, private_key):
    # Match the uploader's OpenSSL -stream AuthEnvelopedData profile. The
    # primitive OCTET STRING chunks can be authenticated as one GCM stream.
    _expect(source, b"\x30\x80" + AUTH_ENVELOPED_DATA + b"\xa0\x80\x30\x80\x02\x01\x00")
    key = _recipient_key(source, certificate, private_key)
    _expect(source, b"\x30\x80" + CMS_DATA)
    algorithm = BytesIO(_value(source, b"\x30", limit=256))
    _expect(algorithm, AES_256_GCM)
    params = BytesIO(_value(algorithm, b"\x30", limit=64))
    _expect(params, b"\x04\x0c")
    nonce = _read(params, 12)
    _expect(params, b"\x02\x01\x10")
    if params.read(1) or algorithm.read(1):
        raise ValueError("Unexpected backup cipher parameters")

    decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).decryptor()
    _expect(source, b"\xa0\x80")
    while (tag := _read(source, 1)) == b"\x04":
        ciphertext = _value(source, limit=65536)
        output.write(decryptor.update(ciphertext))
    if tag != b"\x00":
        raise ValueError("Unexpected encrypted backup content")
    _expect(source, b"\x00" + END + b"\x04\x10")
    authentication_tag = _read(source, 16)
    _expect(source, END * 3)
    if source.read(1):
        raise ValueError("Unexpected data after backup envelope")
    output.write(decryptor.finalize_with_tag(authentication_tag))


def decrypt_backup(source: Path, output: Path, certificate_path: Path, private_key_path: Path):
    certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
    private_key = serialization.load_pem_private_key(private_key_path.read_bytes(), password=None)
    public_key = certificate.public_key()
    if (not isinstance(private_key, rsa.RSAPrivateKey) or not isinstance(public_key, rsa.RSAPublicKey)
            or private_key.public_key().public_numbers() != public_key.public_numbers()):
        raise ValueError("Recovery key does not match the RSA certificate")
    # Plaintext stays private until the entire envelope authenticates.
    with tempfile.TemporaryDirectory(prefix=".predict-decrypt-", dir=output.parent) as directory:
        staging = Path(directory) / "backup.dump"
        fd = os.open(staging, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as target, source.open("rb") as encrypted:
            _decrypt_stream(encrypted, target, certificate, private_key)
            target.flush()
            os.fsync(target.fileno())
        os.link(staging, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    try:
        decrypt_backup(args.input, args.output, args.certificate, args.key)
    except InvalidTag:
        parser.exit(1, "Backup ciphertext failed authentication. No dump was published.\n")
    except (ValueError, OSError) as error:
        parser.exit(1, f"Backup could not be decrypted: {error}\n")


if __name__ == "__main__":
    main()
