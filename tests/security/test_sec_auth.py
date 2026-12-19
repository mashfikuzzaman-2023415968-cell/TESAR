"""Mutual authentication (spec 6.4, S.3.5, S.4): replay, reflection, channel
binding, unknown/revoked devices, rogue coordinators — over real TLS."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from pathlib import Path

import pytest

from mdc.common import auth as A
from mdc.common import protocol as P
from mdc.common import tls
from mdc.common.credentials import JoinCode, read_join_file
from mdc.coordinator.certs import CertInfo
from mdc.coordinator.enrollment import DeviceRegistry
from tests.helpers.handshake import coordinator_side, hello_for, worker_side

pytestmark = [pytest.mark.security, pytest.mark.integration]


async def run_handshake(
    cert: CertInfo,
    registry: DeviceRegistry,
    code: JoinCode,
    proof_secret_override: bytes | None = None,
) -> tuple[str, str]:
    """Coordinator + worker over TLS loopback; return (coordinator result, worker result)."""
    results: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            results.set_result(
                await coordinator_side(
                    reader, writer, registry, cert.fingerprint, proof_secret_override
                )
            )
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_server(
        handle, "127.0.0.1", 0, ssl=tls.server_context(cert.cert_path, cert.key_path)
    )
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await tls.connect_pinned("127.0.0.1", port, code.fp, 5)
        try:
            worker_result = await asyncio.wait_for(worker_side(reader, writer, code), 5)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        coord_result = await asyncio.wait_for(results, 5)
    finally:
        server.close()
        await server.wait_closed()
    return coord_result, worker_result


async def test_enrolled_device_authenticates_mutually(
    tls_cert: CertInfo, registry: DeviceRegistry, enrolled: Callable[..., Path]
) -> None:
    code = read_join_file(enrolled("phone-a"))
    assert await run_handshake(tls_cert, registry, code) == ("welcome", "ok")


async def test_unknown_device_rejected(tls_cert: CertInfo, registry: DeviceRegistry) -> None:
    code = JoinCode("127.0.0.1", 1, "w_unknown", "ghost", A.make_secret(), tls_cert.fingerprint)
    assert await run_handshake(tls_cert, registry, code) == ("auth", "rejected:auth")


async def test_revoked_device_rejected(
    tls_cert: CertInfo, registry: DeviceRegistry, enrolled: Callable[..., Path]
) -> None:
    code = read_join_file(enrolled("phone-b"))
    registry.revoke("phone-b")
    assert await run_handshake(tls_cert, registry, code) == ("revoked", "rejected:revoked")


async def test_wrong_secret_rejected(
    tls_cert: CertInfo, registry: DeviceRegistry, enrolled: Callable[..., Path]
) -> None:
    code = read_join_file(enrolled("phone-c"))
    forged = JoinCode(code.host, code.port, code.worker_id, code.name, A.make_secret(), code.fp)
    assert await run_handshake(tls_cert, registry, forged) == ("auth", "rejected:auth")


async def test_rotated_secret_old_code_rejected(
    tls_cert: CertInfo, registry: DeviceRegistry, enrolled: Callable[..., Path]
) -> None:
    old = read_join_file(enrolled("phone-d"))
    new = registry.rotate_secret("phone-d", old.host, old.port, tls_cert.fingerprint)
    assert await run_handshake(tls_cert, registry, old) == ("auth", "rejected:auth")
    assert await run_handshake(tls_cert, registry, new) == ("welcome", "ok")


async def test_rogue_coordinator_without_secret_fails_proof(
    tls_cert: CertInfo, registry: DeviceRegistry, enrolled: Callable[..., Path]
) -> None:
    # Even with the right certificate (e.g. a stolen key), a coordinator that
    # does not know the device secret cannot produce a valid WELCOME proof.
    code = read_join_file(enrolled("phone-e"))
    result = await run_handshake(tls_cert, registry, code, proof_secret_override=A.make_secret())
    assert result == ("welcome", "proof_failed")


def test_replayed_hello_rejected() -> None:
    secret = A.make_secret()
    code = JoinCode("h", 1, "w_1", "n", secret, "sha256:" + "a" * 64)
    nonce_c1, nonce_c2, nonce_w = A.make_nonce(), A.make_nonce(), A.make_nonce()
    recorded = hello_for(code, nonce_c1, nonce_w).header["auth"]
    # The attacker replays the recorded HELLO on a new connection (new nonce_c).
    assert not A.verify_worker_auth(secret, nonce_c2, nonce_w, "w_1", code.fp, recorded)
    assert A.verify_worker_auth(secret, nonce_c1, nonce_w, "w_1", code.fp, recorded)


def test_reflected_proof_rejected() -> None:
    secret = A.make_secret()
    nonce_c, nonce_w = A.make_nonce(), A.make_nonce()
    fp = "sha256:" + "b" * 64
    # An attacker posing as a worker obtains a coordinator proof and sends it back as HELLO auth,
    # even choosing nonces so that the field order lines up.
    proof = A.coordinator_proof(secret, nonce_w, nonce_c, "w_1", fp)
    assert not A.verify_worker_auth(secret, nonce_c, nonce_w, "w_1", fp, proof)


def test_wrong_fingerprint_rejected() -> None:
    # Channel binding: a MITM terminating TLS with its own certificate makes the
    # worker MAC over the MITM's fingerprint, which the real coordinator rejects.
    secret = A.make_secret()
    nonce_c, nonce_w = A.make_nonce(), A.make_nonce()
    mitm_fp, real_fp = "sha256:" + "c" * 64, "sha256:" + "d" * 64
    auth = A.worker_auth(secret, nonce_c, nonce_w, "w_1", mitm_fp)
    assert not A.verify_worker_auth(secret, nonce_c, nonce_w, "w_1", real_fp, auth)


async def test_non_hello_first_message_is_protocol_reject(
    tls_cert: CertInfo, registry: DeviceRegistry
) -> None:
    results: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            results.set_result(
                await coordinator_side(reader, writer, registry, tls_cert.fingerprint)
            )
        finally:
            writer.close()

    server = await asyncio.start_server(
        handle, "127.0.0.1", 0, ssl=tls.server_context(tls_cert.cert_path, tls_cert.key_path)
    )
    port = server.sockets[0].getsockname()[1]
    reader, writer = await tls.connect_pinned("127.0.0.1", port, tls_cert.fingerprint, 5)
    await P.read_frame(reader)  # CHALLENGE
    await P.write_frame(writer, P.make_message(P.PING, seq=1, t_c=0.0), asyncio.Lock())
    reply = await asyncio.wait_for(P.read_frame(reader), 5)
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    server.close()
    await server.wait_closed()
    assert reply.type == P.REJECT
    assert reply.header["reason"] == "protocol"
    assert await results == "protocol"
