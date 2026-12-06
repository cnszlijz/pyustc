"""Software WebAuthn passkey support for USTC CAS.

Implements a software authenticator (ES256 / alg -7, ``fmt="none"`` attestation)
that talks to the ``/cas/webauthn/*`` endpoints of ``id.ustc.edu.cn``.

Security notes
--------------
* The private key is stored as PKCS#8 PEM inside the JSON passkey file.
  Treat that file like a password: keep it private, do not commit it.
* ``sign_count`` is monotonically increasing and persisted on every login.
  Do not use the same passkey file concurrently from multiple processes.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import AsyncClient

_RP_ID = "id.ustc.edu.cn"
_ORIGIN = f"https://{_RP_ID}"
_RP_ID_HASH = hashlib.sha256(_RP_ID.encode()).digest()
# flags: UP=1 (bit0), UV=1 (bit2), AT=1 (bit6) for registration
_FLAGS_REG = 0x45
# flags for assertion: UP + UV, no attested credential data
_FLAGS_AUTH = 0x05
_ZERO_AAGUID = b"\x00" * 16

# RSA public key used to encrypt the per-request AES key for
# ``/cas/webauthn/authenticate``. Embedded in the login page JS.
_RSA_PUBLIC_KEY = """\
-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAjVr1zKwohU3xA0afprWLSQvIymaSH/V27MedFc+CecXSnORIFMAp4uEIb4taDq/2X4eMeTI66Mu/rB5GKSFDbExF2Gu4NaO/CNDpf1gHMScUrIFCh4CDqzBnx17kclvezLkIK0T8FVa4cRsINvzjbnA6jUSMaf6Fm1n9wTAtW6QYBjssGOEtCj+c38PTBdFMmJbXp3brt1tEBesz6lb3Fjp76FGvDZ08xtYG8fxYPuiMwKU04eS+mcX/BunwgpU3zwekHYB+PWRIvq0lBry9Wms25sJE5T/RAv5fEuMLbBkfcZK3+7ivSZthTmPpr2Ap/ji70ZZ6u2jvR5VJq+LJHQIDAQAB
-----END PUBLIC KEY-----"""


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _cose_es256_public_key(public_key: ec.EllipticCurvePublicKey) -> bytes:
    """Encode an EC P-256 public key as a COSE_Key (CBOR map, alg -7)."""
    numbers = public_key.public_numbers()
    x = numbers.x.to_bytes(32, "big")
    y = numbers.y.to_bytes(32, "big")
    # COSE_Key: {1: 2 (kty EC2), 3: -7 (alg ES256), -1: 1 (crv P-256), -2: x, -3: y}
    return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: x, -3: y})


@dataclass
class Passkey:
    """A software WebAuthn credential registered on USTC CAS."""

    credential_id: bytes
    private_key_pem: bytes
    user_handle: bytes
    username: str
    nickname: str = "pyustc"
    sign_count: int = 0

    # -- serialization ------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "credentialId": _b64u_encode(self.credential_id),
            "privateKeyPem": self.private_key_pem.decode("ascii"),
            "userHandle": _b64u_encode(self.user_handle),
            "username": self.username,
            "nickname": self.nickname,
            "signCount": self.sign_count,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Passkey":
        return cls(
            credential_id=_b64u_decode(data["credentialId"]),
            private_key_pem=data["privateKeyPem"].encode("ascii"),
            user_handle=_b64u_decode(data["userHandle"]),
            username=data["username"],
            nickname=data.get("nickname", "pyustc"),
            sign_count=int(data.get("signCount", 0)),
        )

    def save(self, path: str | Path) -> None:
        """Write the passkey to a JSON file with mode 0600."""
        p = Path(path)
        p.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            p.chmod(0o600)

    @classmethod
    def load(cls, path: str | Path) -> "Passkey":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    # -- crypto -------------------------------------------------------------
    def _private_key(self) -> ec.EllipticCurvePrivateKey:
        key = serialization.load_pem_private_key(self.private_key_pem, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise TypeError("Passkey private key is not an EC key")
        return key

    def public_key_cose(self) -> bytes:
        return _cose_es256_public_key(self._private_key().public_key())

    def _sign(self, message: bytes) -> bytes:
        """ECDSA-SHA256 over ``message``; returns ASN.1/DER signature."""
        return self._private_key().sign(message, ec.ECDSA(hashes.SHA256()))

    # -- registration -------------------------------------------------------
    def build_attestation_object(self) -> bytes:
        """Build a ``fmt="none"`` attestationObject for this credential."""
        cose = self.public_key_cose()
        auth_data = (
            _RP_ID_HASH
            + bytes([_FLAGS_REG])
            + self.sign_count.to_bytes(4, "big")
            + _ZERO_AAGUID
            + len(self.credential_id).to_bytes(2, "big")
            + self.credential_id
            + cose
        )
        return cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})

    @staticmethod
    def build_client_data_json(kind: str, challenge_b64u: str) -> bytes:
        """Serialize clientDataJSON exactly like browsers do."""
        return json.dumps(
            {
                "type": kind,
                "challenge": challenge_b64u,
                "origin": _ORIGIN,
                "crossOrigin": False,
            },
            separators=(",", ":"),
        ).encode("utf-8")

    # -- assertion ----------------------------------------------------------
    def build_assertion(
        self, challenge_b64u: str
    ) -> tuple[bytes, bytes, bytes]:
        """Produce (authenticatorData, clientDataJSON, signature DER)."""
        client_data = self.build_client_data_json("webauthn.get", challenge_b64u)
        auth_data = (
            _RP_ID_HASH
            + bytes([_FLAGS_AUTH])
            + self.sign_count.to_bytes(4, "big")
        )
        sig_input = auth_data + hashlib.sha256(client_data).digest()
        signature = self._sign(sig_input)
        return auth_data, client_data, signature


# ---------------------------------------------------------------------------
# Server flows
# ---------------------------------------------------------------------------


def generate_passkey(username: str, nickname: str = "pyustc") -> Passkey:
    """Create a fresh ES256 keypair + random credential id (not yet registered)."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return Passkey(
        credential_id=os.urandom(32),
        private_key_pem=pem,
        user_handle=b"",  # filled in by register()
        username=username,
        nickname=nickname,
    )


async def register(
    client: AsyncClient,
    username: str,
    nickname: str = "pyustc",
    require_resident_key: bool = False,
) -> Passkey:
    """Register a new software passkey on an already-authenticated CAS session.

    ``client`` must already hold a valid ``SOURCEID_TGC`` cookie.
    """
    # CAS requires a session context for WebAuthn; visiting /cas/account seeds it.
    await client.get("/cas/account", follow_redirects=True)

    res = await client.post(
        "/cas/webauthn/register",
        data={
            "username": username,
            "displayName": username,
            "credentialNickname": nickname,
            "requireResidentKey": "true" if require_resident_key else "false",
            "sessionToken": "null",
        },
        headers={
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Origin": _ORIGIN,
            "Referer": f"{_ORIGIN}/cas/",
            "X-CSRF-TOKEN": "csrfToken",
        },
    )
    res.raise_for_status()
    body = res.json()
    if not body.get("success"):
        raise RuntimeError(f"WebAuthn register failed: {body}")

    request = body["request"]
    options = request["publicKeyCredentialCreationOptions"]
    challenge = options["challenge"]
    user_handle = _b64u_decode(options["user"]["id"])
    request_id = request["requestId"]
    session_token = request["sessionToken"]

    passkey = generate_passkey(username, nickname)
    passkey.user_handle = user_handle

    attestation = passkey.build_attestation_object()
    client_data = Passkey.build_client_data_json("webauthn.create", challenge)

    payload = {
        "requestId": request_id,
        "credential": {
            "type": "public-key",
            "id": _b64u_encode(passkey.credential_id),
            "response": {
                "attestationObject": _b64u_encode(attestation),
                "clientDataJSON": _b64u_encode(client_data),
                "transports": [],
            },
            "clientExtensionResults": {"credProps": {"rk": require_resident_key}},
        },
        "sessionToken": session_token,
    }
    finish = await client.post(
        "/cas/webauthn/register/finish",
        content=json.dumps(payload),
        headers={
            "Content-Type": "text/plain;charset=UTF-8",
            "Origin": _ORIGIN,
            "Referer": f"{_ORIGIN}/cas/",
            "X-CSRF-TOKEN": "csrfToken",
        },
    )
    finish.raise_for_status()
    finish_body = finish.json()
    if not finish_body.get("success", True):
        raise RuntimeError(f"WebAuthn register finish failed: {finish_body}")
    return passkey


# ---------------------------------------------------------------------------
# Hybrid encryption layer for /cas/webauthn/authenticate
# ---------------------------------------------------------------------------
#
# The portal encrypts the authenticate request with a *random per-request*
# AES-128-ECB key. The key itself is RSA-encrypted with the server's public
# key and sent in the ``privateKey`` header; the response is AES-encrypted
# with the same random key (one or more layers) and must be unwrapped.


def _generate_aes_key() -> bytes:
    """Generate a random 16-byte AES key, returned base64-encoded."""
    return base64.b64encode(os.urandom(16))


def _aes_encrypt_b64(key_b64: bytes, plaintext: str) -> str:
    """AES-128-ECB + Pkcs7 encrypt, return base64. Mirrors ``aesEncryptNew``."""
    key = base64.b64decode(key_b64)
    ct = AES.new(key, AES.MODE_ECB).encrypt(pad(plaintext.encode(), AES.block_size))
    return base64.b64encode(ct).decode("ascii")


def _decrypt_loop(key_b64: bytes, body: str, *, max_rounds: int = 8) -> dict[str, Any]:
    """Recursively AES-ECB-decrypt ``body`` until it parses as JSON.

    Mirrors the portal's ``getUnPackBody``: each round is
    ``base64 decode -> AES-128-ECB decrypt -> try JSON.parse``.
    """
    key = base64.b64decode(key_b64)
    text = body.strip()
    for _ in range(max_rounds):
        with contextlib.suppress(json.JSONDecodeError):
            result = json.loads(text)
            if isinstance(result, dict):
                return result
        ciphertext = base64.b64decode(text)
        plaintext = unpad(
            AES.new(key, AES.MODE_ECB).decrypt(ciphertext), AES.block_size
        )
        text = plaintext.decode("utf-8")
    raise RuntimeError("Failed to decrypt the WebAuthn authenticate response")


def _rsa_encrypt(data: bytes, public_key_pem: str) -> str:
    """RSA encrypt (PKCS#1 v1.5), return base64. Mirrors portal ``rsaEncrypt``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    pub = serialization.load_pem_public_key(public_key_pem.encode())
    ct = pub.encrypt(data, padding.PKCS1v15())
    return base64.b64encode(ct).decode("ascii")


async def authenticate(client: AsyncClient, passkey: Passkey) -> bool:
    """Perform a passkey login. Returns ``False`` on success.

    The return value follows the ``AsyncTokenSetter`` convention used by
    ``CASClient``: ``False`` means "already authenticated, skip the TGC check".
    """
    # The CAS login flow key (``execution``) is bound to the session *before*
    # the WebAuthn ceremony starts; the final form POST must reuse it.
    page = await client.get("/cas/login")
    flow_key = re.search(r'<p id="login-page-flowkey">(.+)</p>', page.text)
    if not flow_key:
        raise RuntimeError("Failed to get the CAS login flow key")
    execution = flow_key.group(1)
    # The login page is a SPA: form "hidden fields" live in hidden <p> tags
    # and are serialised into the POST by frontend JS. Mirror that.
    def _p(field_id: str) -> str:
        m = re.search(
            rf'<p[^>]*id="{re.escape(field_id)}"[^>]*>(.*?)</p>',
            page.text,
            re.DOTALL,
        )
        return m.group(1).strip() if m else ""

    form = {
        "username": passkey.username,
        "_eventId": "validateWebAuthn",
        "geolocation": "",
        "execution": execution,
        "token": _p("login-page-flowkey").split("_", 1)[0],
        "croypto": _p("login-croypto"),
        "risk_payload": _p("risk_payload"),
        "targetSystem": _p("targetSystem") or "sso",
        "siteId": _p("siteId") or "sourceId",
        "riskEngine": "true",
    }

    aes_key = _generate_aes_key()
    body = json.dumps({"username": passkey.username}, separators=(",", ":"))
    encrypted_body = _aes_encrypt_b64(aes_key, body)
    encrypted_key = _rsa_encrypt(aes_key, _RSA_PUBLIC_KEY)

    res = await client.post(
        "/cas/webauthn/authenticate",
        content=encrypted_body,
        headers={
            "Content-Type": "application/json",
            "X-CSRF-TOKEN": "csrfToken",
            "hasCrypto": "true",
            "privateKey": encrypted_key,
        },
    )
    res.raise_for_status()
    body_json = _decrypt_loop(aes_key, res.text)
    if not body_json.get("success"):
        raise RuntimeError(f"WebAuthn authenticate failed: {body_json}")

    request = body_json["request"]
    request_id = request["requestId"]
    options = request["publicKeyCredentialRequestOptions"]
    challenge = options["challenge"]
    session_token = request.get("sessionToken")

    async def _submit_assertion() -> httpx.Response:
        passkey.sign_count += 1
        auth_data, client_data, signature = passkey.build_assertion(challenge)
        payload = {
            "requestId": request_id,
            "credential": {
                "type": "public-key",
                "id": _b64u_encode(passkey.credential_id),
                "response": {
                    "authenticatorData": _b64u_encode(auth_data),
                    "clientDataJSON": _b64u_encode(client_data),
                    "signature": _b64u_encode(signature),
                    "userHandle": _b64u_encode(passkey.user_handle),
                },
                "clientExtensionResults": {},
            },
            "sessionToken": session_token,
        }
        return await client.post(
            "/cas/webauthn/authenticate/finish",
            content=json.dumps(payload),
            headers={
                "Content-Type": "text/plain;charset=UTF-8",
                "Origin": _ORIGIN,
                "Referer": f"{_ORIGIN}/cas/login",
                "X-CSRF-TOKEN": "csrfToken",
            },
        )

    finish = await _submit_assertion()
    if finish.status_code == 400:
        # Local sign counter fell behind the server (e.g. a previous login
        # succeeded server-side but the client crashed). Sync and retry once.
        m = re.search(r"Expected minimum: (\d+)", finish.text)
        if m:
            passkey.sign_count = int(m.group(1)) - 1
            finish = await _submit_assertion()
    if finish.status_code != 200:
        raise RuntimeError(
            f"WebAuthn authenticate finish HTTP {finish.status_code}: {finish.text[:500]}"
        )
    finish_body = _decrypt_loop(aes_key, finish.text)
    if not finish_body.get("success", True):
        raise RuntimeError(f"WebAuthn authenticate finish failed: {finish_body}")

    return False


__all__ = ["Passkey", "authenticate", "generate_passkey", "register"]
