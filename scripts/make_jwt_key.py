"""Ek baar chalao: Identity ke liye RSA private key banata hai.

Private key se Identity tokens pe sign karti hai. Public key isi se nikalti hai,
aur baaki services use JWKS endpoint se lengi.
"""
import argparse
import hashlib
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def main() -> None:
    parser = argparse.ArgumentParser(description="Identity ke liye RSA private key banao")
    parser.add_argument("--out", required=True, help="private key file ka poora path")
    args = parser.parse_args()

    out = Path(args.out)
    if out.exists():
        # Purani key mitane se saare chalu tokens toot jaayenge. Rotation ka alag tareeka hai.
        raise SystemExit(f"{out} pehle se hai. Ise overwrite nahi karunga.")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),  # local dev; production mein secret store
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pem)

    public_der = key.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    kid = hashlib.sha256(public_der).hexdigest()[:16]

    print("private key bani :", out)
    print("kid              :", kid)
    print("Ab .env mein likho: JWT_PRIVATE_KEY_PATH=" + str(out))


if __name__ == "__main__":
    main()