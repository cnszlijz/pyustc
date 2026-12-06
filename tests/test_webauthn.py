"""Unit tests for the software WebAuthn passkey implementation.

All HTTP interactions are mocked with ``httpx.MockTransport``; no network.
"""

import base64
import hashlib
import json

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import AsyncClient, MockTransport, Response

from pyustc.cas import webauthn
from pyustc.cas.webauthn import Passkey, authenticate, generate_passkey, register

RP_ID_HASH = hashlib.sha256(b"id.ustc.edu.cn").digest()


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


# ---------------------------------------------------------------------------
# Passkey primitive tests
# ---------------------------------------------------------------------------


def test_generate_passkey_shape():
    pk = generate_passkey("PB123", nickname="test")
    assert len(pk.credential_id) == 32
    assert pk.sign_count == 0
    assert pk.username == "PB123"
    assert pk.nickname == "test"
    # private key PEM is loadable and is P-256
    key = serialization.load_pem_private_key(pk.private_key_pem, password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    assert key.curve.name == "secp256r1"


def test_passkey_serialization_roundtrip(tmp_path):
    pk = generate_passkey("PB123")
    pk.user_handle = b"\x01\x02\x03"
    pk.sign_count = 7
    path = tmp_path / "pk.json"
    pk.save(path)
    loaded = Passkey.load(path)
    assert loaded.credential_id == pk.credential_id
    assert loaded.private_key_pem == pk.private_key_pem
    assert loaded.user_handle == b"\x01\x02\x03"
    assert loaded.sign_count == 7
    assert loaded.username == "PB123"


def test_attestation_object_structure():
    pk = generate_passkey("PB123")
    att = pk.build_attestation_object()
    decoded = cbor2.loads(att)
    assert decoded["fmt"] == "none"
    assert decoded["attStmt"] == {}

    auth = decoded["authData"]
    assert auth[:32] == RP_ID_HASH
    assert auth[32] == 0x45  # UP|UV|AT
    assert int.from_bytes(auth[33:37], "big") == 0  # signCount
    assert auth[37:53] == b"\x00" * 16  # zero AAGUID
    cred_len = int.from_bytes(auth[53:55], "big")
    assert cred_len == 32
    assert auth[55:87] == pk.credential_id
    cose = cbor2.loads(auth[87:])
    assert cose[1] == 2 and cose[3] == -7 and cose[-1] == 1
    assert len(cose[-2]) == 32 and len(cose[-3]) == 32


def test_client_data_json_format():
    cdj = Passkey.build_client_data_json("webauthn.get", "CHALLENGE")
    parsed = json.loads(cdj)
    assert parsed == {
        "type": "webauthn.get",
        "challenge": "CHALLENGE",
        "origin": "https://id.ustc.edu.cn",
        "crossOrigin": False,
    }


def test_assertion_signature_verifies():
    pk = generate_passkey("PB123")
    pk.sign_count = 5
    challenge = _b64u(b"challenge-bytes")
    auth_data, client_data, signature = pk.build_assertion(challenge)

    # authData layout
    assert auth_data[:32] == RP_ID_HASH
    assert auth_data[32] == 0x05  # UP|UV, no AT
    assert int.from_bytes(auth_data[33:37], "big") == 5

    # signature must verify over authData || SHA256(clientDataJSON)
    sig_input = auth_data + hashlib.sha256(client_data).digest()
    pub = serialization.load_pem_private_key(
        pk.private_key_pem, password=None
    ).public_key()
    pub.verify(signature, sig_input, ec.ECDSA(hashes.SHA256()))  # raises on bad sig


# ---------------------------------------------------------------------------
# Server-flow tests with mocked HTTP
# ---------------------------------------------------------------------------


def _register_options() -> dict:
    return {
        "rp": {"name": "SourceID", "id": "id.ustc.edu.cn"},
        "user": {
            "name": "PB123",
            "displayName": "PB123",
            "id": _b64u(b"user-handle-32-bytes-padded-xxxx"),
        },
        "challenge": _b64u(b"server-challenge"),
        "pubKeyCredParams": [{"alg": -7, "type": "public-key"}],
        "authenticatorSelection": {
            "requireResidentKey": False,
            "residentKey": "discouraged",
        },
        "attestation": "direct",
    }


@pytest.mark.asyncio
async def test_register_flow():
    seen: dict = {}

    def handler(request):
        if request.url.path == "/cas/webauthn/register":
            seen["register_form"] = request.content.decode()
            return Response(
                200,
                json={
                    "success": True,
                    "request": {
                        "requestId": "RID",
                        "publicKeyCredentialCreationOptions": _register_options(),
                        "sessionToken": "ST",
                    },
                },
            )
        if request.url.path == "/cas/webauthn/register/finish":
            seen["finish_body"] = json.loads(request.content.decode())
            return Response(200, json={"success": True})
        return Response(404)

    async with AsyncClient(
        base_url="https://id.ustc.edu.cn", transport=MockTransport(handler)
    ) as client:
        pk = await register(client, "PB123", nickname="demo")

    # form body contains required fields
    assert "username=PB123" in seen["register_form"]
    assert "credentialNickname=demo" in seen["register_form"]
    assert "requireResidentKey=false" in seen["register_form"]

    body = seen["finish_body"]
    assert body["requestId"] == "RID"
    assert body["sessionToken"] == "ST"
    cred = body["credential"]
    assert cred["type"] == "public-key"
    assert cred["id"] == _b64u(pk.credential_id)
    # attestationObject round-trips and carries our credential id
    att = cbor2.loads(
        base64.urlsafe_b64decode(cred["response"]["attestationObject"] + "==")
    )
    assert att["fmt"] == "none"
    # clientDataJSON is webauthn.create with the server challenge
    cdj = json.loads(
        base64.urlsafe_b64decode(cred["response"]["clientDataJSON"] + "==")
    )
    assert cdj["type"] == "webauthn.create"
    assert cdj["challenge"] == _b64u(b"server-challenge")
    assert pk.user_handle == b"user-handle-32-bytes-padded-xxxx"


@pytest.mark.asyncio
async def test_authenticate_flow(monkeypatch):
    from Crypto.Cipher import AES as _AES
    from Crypto.Util.Padding import unpad as _unpad

    from pyustc.cas import webauthn as wb

    pk = generate_passkey("PB123")
    pk.user_handle = b"user-handle-32-bytes-padded-xxxx"
    seen: dict = {}

    # Pin the per-request AES key so the mock server can decrypt/encrypt.
    fixed_key = b"fixed-aes-key-16"  # exactly 16 bytes
    fixed_key_b64 = base64.b64encode(fixed_key)
    monkeypatch.setattr(wb, "_generate_aes_key", lambda: fixed_key_b64)
    monkeypatch.setattr(wb, "_rsa_encrypt", lambda data, pem: "RSA_ENCRYPTED_KEY")

    server_response = {
        "success": True,
        "request": {
            "requestId": "ARID",
            "publicKeyCredentialRequestOptions": {
                "challenge": _b64u(b"login-challenge"),
                "rpId": "id.ustc.edu.cn",
                "allowCredentials": [],
            },
            "sessionToken": None,
        },
    }

    def handler(request):
        if request.url.path == "/cas/webauthn/authenticate":
            seen["auth_req_body"] = request.content.decode()
            seen["auth_req_csrf"] = request.headers.get("X-CSRF-TOKEN")
            seen["auth_req_hascrypto"] = request.headers.get("hasCrypto")
            seen["auth_req_privatekey"] = request.headers.get("privateKey")
            # Decrypt the request body with the pinned key to verify content
            ct = base64.b64decode(seen["auth_req_body"])
            pt = _unpad(_AES.new(fixed_key, _AES.MODE_ECB).decrypt(ct), 16)
            seen["auth_req_plaintext"] = json.loads(pt.decode())
            # Return encrypted response (double-encrypted to exercise the loop)
            inner = json.dumps(server_response)
            once = wb._aes_encrypt_b64(fixed_key_b64, inner)
            twice = wb._aes_encrypt_b64(fixed_key_b64, once)
            return Response(200, text=twice)
        if request.url.path == "/cas/webauthn/authenticate/finish":
            seen["finish"] = json.loads(request.content.decode())
            return Response(200, json={"success": True})
        return Response(404)

    async with AsyncClient(
        base_url="https://id.ustc.edu.cn", transport=MockTransport(handler)
    ) as client:
        result = await authenticate(client, pk)

    assert result is False  # token_setter convention: False == authenticated

    # /authenticate body is AES-encrypted {"username": "PB123"}
    assert seen["auth_req_plaintext"] == {"username": "PB123"}
    assert seen["auth_req_csrf"] == "csrfToken"
    assert seen["auth_req_hascrypto"] == "true"
    assert seen["auth_req_privatekey"] == "RSA_ENCRYPTED_KEY"

    body = seen["finish"]
    assert body["requestId"] == "ARID"
    assert body["sessionToken"] is None
    resp = body["credential"]["response"]
    assert body["credential"]["id"] == _b64u(pk.credential_id)
    # userHandle must be returned
    assert resp["userHandle"] == _b64u(b"user-handle-32-bytes-padded-xxxx")

    # sign_count incremented
    assert pk.sign_count == 1
    auth_data = base64.urlsafe_b64decode(resp["authenticatorData"] + "==")
    assert int.from_bytes(auth_data[33:37], "big") == 1

    # signature verifies
    cdj = base64.urlsafe_b64decode(resp["clientDataJSON"] + "==")
    sig = base64.urlsafe_b64decode(resp["signature"] + "==")
    pub = serialization.load_pem_private_key(
        pk.private_key_pem, password=None
    ).public_key()
    pub.verify(sig, auth_data + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))


@pytest.mark.asyncio
async def test_register_raises_on_failure():
    def handler(request):
        return Response(200, json={"success": False, "error": "boom"})

    async with AsyncClient(
        base_url="https://id.ustc.edu.cn", transport=MockTransport(handler)
    ) as client:
        with pytest.raises(RuntimeError, match="register failed"):
            await register(client, "PB123")


@pytest.mark.asyncio
async def test_authenticate_raises_on_failure():
    def handler(request):
        return Response(200, json={"success": False, "error": "nope"})

    async with AsyncClient(
        base_url="https://id.ustc.edu.cn", transport=MockTransport(handler)
    ) as client:
        pk = generate_passkey("PB123")
        with pytest.raises(RuntimeError, match="authenticate failed"):
            await authenticate(client, pk)


def test_module_exports():
    assert set(webauthn.__all__) == {
        "Passkey",
        "authenticate",
        "generate_passkey",
        "register",
    }
