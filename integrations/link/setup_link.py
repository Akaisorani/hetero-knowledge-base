"""Create one route offline. Only routes.json belongs on the relay."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import secrets

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def identity(folder, role):
    folder.mkdir(mode=0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    name = role + ".kb.invalid"
    dn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(dn).issuer_name(dn)
            .serial_number(x509.random_serial_number()).public_key(key.public_key())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    write(folder / "identity.pem", cert + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert


def create(root, gateway, port, clients=1, stun=None):
    if not 1 <= clients <= 12 or not gateway or not 1 <= port <= 65535:
        raise ValueError("Expected 1 to 12 clients per host route and a valid gateway")
    if stun and not stun.startswith("stun:"):
        raise ValueError("Expected stun:host:port")
    root.mkdir(mode=0o700)
    write(root / ".gitignore", b"*\n")
    route = secrets.token_hex(16)
    keys = {}
    host=identity(root/"host","host")
    peers=[]
    for name in ["host","client"]+[f"client-{i}" for i in range(2,clients+1)]:
        keys[name]=secrets.token_hex(32)
        if name!="host":
            peers.append(identity(root/name,name))
            write(root/name/"peer.pem", host)
        write(root/name/"route.json",json.dumps(dict(gateway=gateway,port=port,route=route,
              role="host" if name=="host" else "client",slot=name,key=keys[name],stun=stun)).encode())
    write(root/"host/peer.pem",b"".join(peers))
    write(root/"routes.json",json.dumps({route:keys}).encode())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("directory", type=Path)
    p.add_argument("gateway")
    p.add_argument("--port", type=int, default=38763)
    p.add_argument("--clients",type=int,default=1)
    p.add_argument("--stun")
    args = p.parse_args()
    create(args.directory, args.gateway, args.port,args.clients,args.stun)
