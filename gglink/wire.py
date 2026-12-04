import base64
import datetime as dt
import hashlib
import ipaddress
import json
import os
import socket
import ssl
import struct
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.x509.oid import NameOID


PORT = 48361
DISCOVERY_PORT = 48362
VERSION = 'gglink/1'
MAX_FRAME = 1024 * 1024


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def recv_exact(sock, length):
    result = bytearray()
    while len(result) < length:
        block = sock.recv(min(65536, length - len(result)))
        if not block:
            raise EOFError('连接已断开')
        result.extend(block)
    return bytes(result)


def send(sock, value):
    payload = encode(value)
    if len(payload) > MAX_FRAME:
        raise ValueError('消息过大')
    sock.sendall(struct.pack('!I', len(payload)) + payload)


def receive(sock):
    size = struct.unpack('!I', recv_exact(sock, 4))[0]
    if not 0 < size <= MAX_FRAME:
        raise ValueError('消息长度无效')
    value = json.loads(recv_exact(sock, size))
    if not isinstance(value, dict):
        raise ValueError('消息类型无效')
    return value


def b64(data):
    return base64.b64encode(data).decode('ascii')


def unb64(data):
    return base64.b64decode(data, validate=True)


def fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def local_ip(address):
    ip = ipaddress.ip_address(address)
    return (ip.is_private or ip.is_link_local or ip.is_loopback) and not ip.is_unspecified


def transcript(nonce, server_id, client_id, purpose):
    return encode([VERSION, nonce, server_id, client_id, purpose])


class Identity:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        key_path = self.directory / 'device.key'
        cert_path = self.directory / 'device.pem'
        if not key_path.exists() or not cert_path.exists():
            self.create(key_path, cert_path)
        self.key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        self.der = cert.public_bytes(serialization.Encoding.DER)
        self.id = fingerprint(self.der)
        self.server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.server.minimum_version = ssl.TLSVersion.TLSv1_3
        self.server.load_cert_chain(cert_path, key_path)
        self.client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client.minimum_version = ssl.TLSVersion.TLSv1_3
        self.client.check_hostname = False
        self.client.verify_mode = ssl.CERT_NONE

    @staticmethod
    def create(key_path, cert_path):
        key = Ed25519PrivateKey.generate()
        now = dt.datetime.now(dt.timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'GGlink')])
        cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=3650)).sign(key, None))
        with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'wb') as file:
            file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    def accept(self, sock):
        nonce = os.urandom(32).hex()
        send(sock, {'version': VERSION, 'nonce': nonce})
        hello = receive(sock)
        der = unb64(hello['certificate'])
        remote = fingerprint(der)
        purpose = hello['purpose']
        if purpose not in ('pair', 'control', 'content') or remote == self.id:
            raise ValueError('连接用途无效')
        key = x509.load_der_x509_certificate(der).public_key()
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError('设备身份证书无效')
        proof = transcript(nonce, self.id, remote, purpose)
        key.verify(unb64(hello['signature']), proof)
        return remote, purpose, pairing_code(proof)

    def connect(self, address, purpose, expected=None):
        raw = socket.create_connection(address, timeout=3)
        sock = raw
        try:
            if not local_ip(raw.getpeername()[0]):
                raise ValueError('请连接局域网内的设备')
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock = self.client.wrap_socket(raw)
            remote = fingerprint(sock.getpeercert(binary_form=True))
            if remote == self.id or (expected is not None and remote != expected):
                raise ValueError('对方设备身份与已配对记录不一致')
            welcome = receive(sock)
            if welcome.get('version') != VERSION or len(bytes.fromhex(welcome['nonce'])) != 32:
                raise ValueError('协议版本或连接凭据无效')
            proof = transcript(welcome['nonce'], remote, self.id, purpose)
            send(sock, {'purpose': purpose, 'certificate': b64(self.der), 'signature': b64(self.key.sign(proof))})
            return sock, remote, pairing_code(proof)
        except BaseException:
            sock.close()
            raise


def pairing_code(proof):
    code = hashlib.sha256(proof).hexdigest()[:12].upper()
    return ' '.join(code[i:i + 4] for i in range(0, 12, 4))
