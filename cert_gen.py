"""
cert_gen.py — Automatic self-signed TLS certificate generator for CamBridge.

Modern mobile browsers (iOS Safari, Android Chrome) block navigator.mediaDevices.getUserMedia()
on non-localhost HTTP origins. Generating a local self-signed certificate unlocks HTTPS over LAN
with zero internet access or external CA required.
"""

from datetime import datetime, timedelta, timezone
import ipaddress
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def ensure_certificates(
    lan_ip: str,
    cert_path: Path = Path("cert.pem"),
    key_path: Path = Path("key.pem"),
) -> tuple[Path, Path]:
    """Check for cert.pem and key.pem; generate a self-signed pair if missing."""
    if cert_path.exists() and key_path.exists():
        return cert_path, key_path

    # Generate a 2048-bit RSA private key
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "CamBridge Local"),
            x509.NameAttribute(NameOID.COMMON_NAME, lan_ip),
        ]
    )

    now = datetime.now(timezone.utc)

    # Include LAN IP, loopback IP, and localhost in Subject Alternative Names (SAN)
    san_entries: list[x509.GeneralName] = [
        x509.IPAddress(ipaddress.ip_address(lan_ip)),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.DNSName("localhost"),
    ]

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(private_key, hashes.SHA256())
    )

    key_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = cert.public_bytes(serialization.Encoding.PEM)

    key_path.write_bytes(key_bytes)
    cert_path.write_bytes(cert_bytes)

    return cert_path, key_path
