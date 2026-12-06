"""Builds the SLREC2 test vectors of `contracts/recording/slrec-v2.md` Section 16.5 as a
manifest in the Section 16.2 format.

The objects come from a test-only writer that follows Section 9.5, and from the
mutations and key-holder re-encryptions that Section 16.5 lists. Nothing here imports
decrypt_slrec.py: the writer has its own HPKE seal and hash chain, so a mistake in the
reader cannot hide behind the same mistake in the writer. Every expected outcome is
derived from how the object was built, never from a reader.

Vectors that only the writer can check (`writer-unreadable`, `writer-hedge-tag1`,
`writer-from-compressed`, the `writer-hedge` key comparison) are asserted here while
the objects are built. They have no object for a reader.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

MAGIC = b"SLREC2"
HEADER_LEN, INFO_END, ENC_LEN, WRAP_LEN = 161, 113, 65, 48
FRAME_HEADER_LEN, TAG_LEN, FINAL_CT_LEN = 5, 16, 65
FINAL_FRAME_LEN = FRAME_HEADER_LEN + FINAL_CT_LEN
MIN_OBJECT_LEN = HEADER_LEN + FINAL_FRAME_LEN
DATA, FINAL = 0x00, 0x01
COMPLETE, TRUNCATED = 0x00, 0x01
INFO_LABEL = b"SessionLayer/recording/SLREC2"
HEDGE_LABEL = b"SessionLayer/recording/SLREC2/hedge"
SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
SPKI_COMPRESSED_PREFIX = bytes.fromhex("3039301306072a8648ce3d020106082a8648ce3d030107032200")
P256_P = 2**256 - 2**224 + 2**192 + 2**96 - 1
P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
INLINE_MAX = 64 * 1024

# The RFC 9180 test-vector entry of Section 6.5 (mode 0, kem_id 16, kdf_id 1, aead_id 2),
# from [HPKE-TV] at commit 5f503c564da00b0687b3de75f1dfbdfc4079ad31, a file with SHA-256
# 61fc662f01996cd06d713dacf5e133167bd309a1f329442d53f1e21a47b3ede6.
HPKE_RFC_ENTRY = {
    "ikmE": "a90d3417c3da9cb6c6ae19b4b5dd6cc9529a4cc24efb7ae0ace1f31887a8cd6c",
    "ikmR": "a0ce15d49e28bd47a18a97e147582d814b08cbe00109fed5ec27d1b4e9f6f5e3",
    "skEm": "90345e3a1d116c1dd39ae76d95ab858c142223a63e44f8f85318cfa91a84858e",
    "skRm": "317f915db7bc629c48fe765587897e01e282d3e8445f79f27f65d031a88082b2",
    "pkEm": "04c06b4f6bebc7bb495cb797ab753f911aff80aefb86fd8b6fcc35525f3ab5f03e"
    "0b21bd31a86c6048af3cb2d98e0d3bf01da5cc4c39ff5370d331a4f1f7d5a4e0",
    "pkRm": "04abc7e49a4c6b3566d77d0304addc6ed0e98512ffccf505e6a8e3eb25c685136f"
    "853148544876de76c0f2ef99cdc3a05ccf5ded7860c7c021238f9e2073d2356c",
    "enc": "04c06b4f6bebc7bb495cb797ab753f911aff80aefb86fd8b6fcc35525f3ab5f03e"
    "0b21bd31a86c6048af3cb2d98e0d3bf01da5cc4c39ff5370d331a4f1f7d5a4e0",
    "info": "4f6465206f6e2061204772656369616e2055726e",
    "shared_secret": "48893fecd82f7c3456af6a42d8f56325d21e08c10fa81299986aaff54cde7b49",
    "key": "ee16802a936d5f544771131900ee6973d0551de9e852ece2ef34bf0d5f9e1d1d",
    "base_nonce": "9bc50980832a7b4b58c40161",
    "encryptions0": {
        "aad": "436f756e742d30",
        "pt": "4265617574792069732074727574682c20747275746820626561757479",
        "ct": "58c61a45059d0c5704560e9d88b564a8b63f1364b8d1fcb3c4c6ddc1d291742465e902cd216f8908da49f8f96f",
    },
}


# ---------------------------------------------------------------- HKDF and HPKE seal (RFC 9180)
def _extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt or bytes(32), ikm, hashlib.sha256).digest()


def _expand(prk: bytes, info: bytes, n: int) -> bytes:
    out, t, i = b"", b"", 1
    while len(out) < n:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out, i = out + t, i + 1
    return out[:n]


_KEM = b"KEM\x00\x10"
_HPKE = b"HPKE\x00\x10\x00\x01\x00\x02"


def _lx(suite, salt, label, ikm):
    return _extract(salt, b"HPKE-v1" + suite + label + ikm)


def _le(suite, prk, label, info, n):
    return _expand(prk, n.to_bytes(2, "big") + b"HPKE-v1" + suite + label + info, n)


def derive_keypair(ikm: bytes) -> ec.EllipticCurvePrivateKey:
    """RFC 9180 Section 7.1.3, DHKEM(P-256): bitmask 0xFF, rejection sampling."""
    prk = _lx(_KEM, b"", b"dkp_prk", ikm)
    for counter in range(256):
        sk = int.from_bytes(_le(_KEM, prk, b"candidate", bytes([counter]), 32), "big")
        if 0 < sk < P256_N:
            return ec.derive_private_key(sk, ec.SECP256R1())
    raise ValueError("DeriveKeyPairError")


def point(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def kid_of(pub) -> bytes:
    return hashlib.sha256(SPKI_PREFIX + point(pub)).digest()


def hpke_key_schedule(dh: bytes, enc: bytes, pk_rm: bytes, info: bytes):
    shared = _le(_KEM, _lx(_KEM, b"", b"eae_prk", dh), b"shared_secret", enc + pk_rm, 32)
    ctx = b"\x00" + _lx(_HPKE, b"", b"psk_id_hash", b"") + _lx(_HPKE, b"", b"info_hash", info)
    secret = _lx(_HPKE, shared, b"secret", b"")
    return _le(_HPKE, secret, b"key", ctx, 32), _le(_HPKE, secret, b"base_nonce", ctx, 12)


def seal_base(pk_r, info: bytes, pt: bytes, sk_e, enc: bytes | None = None):
    """SealBase with a given ephemeral key. `enc` overrides the encoding of pkE that goes
    into kem_context, the way a writer could seal over a hybrid-form point."""
    enc = enc if enc is not None else point(sk_e.public_key())
    key, nonce = hpke_key_schedule(sk_e.exchange(ec.ECDH(), pk_r), enc, point(pk_r), info)
    return enc, AESGCM(key).encrypt(nonce, pt, b"")


def hedge(hedge_secret: bytes, g: bytes, recording_id: str, counter: int):
    rid = recording_id.encode()
    tag2 = HEDGE_LABEL + struct.pack(">H", len(rid)) + rid + struct.pack(">Q", counter)
    okm = _expand(_extract(hedge_secret, g), tag2, 64)
    return okm[:32], okm[32:]


def nonce(i: int, t: int) -> bytes:
    return b"\x00\x00\x00" + struct.pack(">QB", i, t)


def aad(i: int, t: int) -> bytes:
    return struct.pack(">QB", i, t)


def chain(p: bytes):
    h, m = bytes(32), 0
    records = p.split(b"\n")[:-1]
    for r in records:
        h = hashlib.sha256(h + r + b"\n").digest()
        m += 1
    return m, h


# ---------------------------------------------------------------- the writer (Section 9.5)
class Sink:
    """Fails the `fail_at`-th append (1-based) `count` times in a row: `refused` leaves it
    unchanged; `partial` writes half and the restore works; `unrestorable` writes half and
    the restore fails; `unreadable` also fails the read-back."""

    def __init__(self, fail_at=None, mode="refused", count=1):
        self.buf, self.n, self.fail_at, self.mode, self.count = bytearray(), 0, fail_at, mode, count

    def append(self, b: bytes) -> bool:
        self.n += 1
        if self.fail_at is not None and self.fail_at <= self.n < self.fail_at + self.count:
            if self.mode != "refused":
                self.buf += b[: len(b) // 2]
            return False
        self.buf += b
        return True

    def restore(self, length: int) -> bool:
        if self.mode in ("unrestorable", "unreadable"):
            return False
        del self.buf[length:]
        return True

    def read_back(self, length: int):
        return None if self.mode == "unreadable" else bytes(self.buf[:length])


class Writer:
    def __init__(
        self,
        pk_r,
        *,
        recording_id,
        fpm=4096,
        budget=1 << 24,
        hedge_secret=bytes([0x5A]) * 32,
        rng=bytes(range(32)),
        counter=0,
        sink=None,
    ):
        self.fpm, self.budget, self.recording_id = fpm, budget, recording_id
        self.data_key, ikm_e = hedge(hedge_secret, rng, recording_id, counter)
        self.sk_e = derive_keypair(ikm_e)
        self.kid = kid_of(pk_r)
        enc = point(self.sk_e.public_key())
        prefix = (
            MAGIC
            + bytes([1, 0])
            + struct.pack(">I", fpm)
            + self.kid
            + struct.pack(">H", ENC_LEN)
            + enc
            + struct.pack(">H", WRAP_LEN)
        )
        info = INFO_LABEL + hashlib.sha256(prefix).digest()
        enc2, wrapped = seal_base(pk_r, info, self.data_key, self.sk_e)
        assert enc2 == enc
        self.sink = sink or Sink()
        assert self.sink.append(prefix + wrapped), "header append failed"
        self.hash = hashlib.sha256(prefix + wrapped)
        self.committed, self.n, self.plaintexts = HEADER_LEN, 0, []
        self.pending, self.status, self.stopped, self.salvaging, self.fin = b"", COMPLETE, False, False, None

    @property
    def payload(self) -> bytes:
        return b"".join(self.plaintexts)

    def push(self, record: bytes) -> None:
        if self.stopped:
            return
        self.pending += record
        while len(self.pending) >= self.fpm and not self.stopped:
            p, self.pending = self.pending[: self.fpm], self.pending[self.fpm :]
            self._seal(p)

    def flush(self) -> None:
        pt_len = len(self.payload)
        if self.stopped or not self.pending or self.n + 2 > -(-(pt_len + len(self.pending)) // 4096) + 65536:
            return
        p, self.pending = self.pending, b""
        self._seal(p)

    def capture_failed(self) -> None:
        while self.pending and not self.stopped:
            p, self.pending = self.pending[: self.fpm], self.pending[self.fpm :]
            self._seal(p)
        self._truncate()

    def _truncate(self) -> None:
        self.stopped, self.status, self.pending = True, TRUNCATED, b""

    def _append(self, b: bytes) -> str:
        if self.salvaging:
            return "unrestorable"
        if self.sink.append(b):
            return "ok"
        if self.sink.restore(self.committed):
            return "restored"
        self.salvaging = True
        return "unrestorable"

    def _seal(self, p: bytes) -> None:
        room = self.budget - self.committed - FINAL_FRAME_LEN - FRAME_HEADER_LEN - TAG_LEN
        if len(p) > room:
            if room >= 1:
                self._seal(p[:room])
            self._truncate()
            return
        c = AESGCM(self.data_key).encrypt(nonce(self.n, DATA), p, aad(self.n, DATA))
        frame = b"\x00" + struct.pack(">I", len(c)) + c
        if self._append(frame) != "ok":
            self._truncate()
            return
        self.hash.update(frame)
        self.committed += len(frame)
        self.n += 1
        self.plaintexts.append(p)

    def finish(self, retries=2):
        while self.pending and not self.stopped:
            p, self.pending = self.pending[: self.fpm], self.pending[self.fpm :]
            self._seal(p)
        if self.fin is None:
            m, h = chain(self.payload)
            trailer = bytes([self.status]) + struct.pack(">QQ", len(self.payload), m) + h
            ct = AESGCM(self.data_key).encrypt(nonce(self.n, FINAL), trailer, aad(self.n, FINAL))
            self.fin = b"\x01" + struct.pack(">I", len(ct)) + ct
        for _ in range(1 + retries):
            r = self._append(self.fin)
            if r != "restored":
                break
        body = self.sink.read_back(self.committed)
        if body is None or hashlib.sha256(body).digest() != self.hash.digest():
            return None, {"status": "failed", "contentDigest": "", "sizeBytes": 0, "hashChainHead": ""}
        obj = body + self.fin
        m, h = chain(self.payload)
        return obj, {
            "id": self.recording_id,
            "status": "finalized" if self.status == COMPLETE else "truncated",
            "sizeBytes": len(obj),
            "contentDigest": "sha256:" + hashlib.sha256(obj).hexdigest(),
            "hashChainHead": "sha256:" + h.hex(),
            "kid": self.kid.hex(),
            "containerFormat": "slrec2",
            "objectVersionId": "v1",
        }


# ---------------------------------------------------------------- GCM tags equal under two keys
_R = 0xE1 << 120


def _gmul(x, y):
    z, v = 0, y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        v = (v >> 1) ^ _R if v & 1 else v >> 1
    return z


def _gpow(x, e):
    r = 1 << 127
    while e:
        if e & 1:
            r = _gmul(r, x)
        x, e = _gmul(x, x), e >> 1
    return r


def _ecb(k, block):
    e = Cipher(algorithms.AES(k), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def _blocks(b):
    return [b[i : i + 16].ljust(16, b"\0") for i in range(0, len(b), 16)]


def _ghash(h, a, c):
    y = 0
    for x in _blocks(a) + _blocks(c) + [(len(a) * 8).to_bytes(8, "big") + (len(c) * 8).to_bytes(8, "big")]:
        y = _gmul(y ^ int.from_bytes(x, "big"), h)
    return y


def collide(k1, n1, k2, n2, a, c, free):
    """Replaces 16-byte block `free` of ciphertext `c` so that its GCM tag is the same
    under (k1, n1) and (k2, n2); returns ciphertext || tag. The key-commitment gap of
    Section 15.3, used for `kid-dual-wrap`."""
    h1, h2 = int.from_bytes(_ecb(k1, bytes(16)), "big"), int.from_bytes(_ecb(k2, bytes(16)), "big")
    s1 = int.from_bytes(_ecb(k1, n1 + b"\0\0\0\1"), "big")
    s2 = int.from_bytes(_ecb(k2, n2 + b"\0\0\0\1"), "big")
    c0 = bytearray(c)
    c0[16 * free : 16 * free + 16] = bytes(16)
    c0 = bytes(c0)
    e = len(_blocks(c0)) + 1 - free
    x = _gmul(_ghash(h1, a, c0) ^ _ghash(h2, a, c0) ^ s1 ^ s2, _gpow(_gpow(h1, e) ^ _gpow(h2, e), (1 << 128) - 2))
    c1 = bytearray(c0)
    c1[16 * free : 16 * free + 16] = x.to_bytes(16, "big")
    c1 = bytes(c1)
    t1 = (_ghash(h1, a, c1) ^ s1).to_bytes(16, "big")
    assert t1 == (_ghash(h2, a, c1) ^ s2).to_bytes(16, "big")
    return c1 + t1


# ---------------------------------------------------------------- payload records
RID = "6f1c3a52-9b0e-4d7a-8c11-2f4e5d6a7b8c"
RID_OTHER = "6f1c3a52-9b0e-4d7a-8c11-2f4e5d6a7b8d"
SID = "0d9e8f7a-6b5c-4d3e-8f21-0a1b2c3d4e5f"


def header(rid: str = RID) -> bytes:
    h = {
        "version": 2,
        "width": 80,
        "height": 24,
        "timestamp": 1700000000,
        "sessionlayer": {"recording_id": rid, "session_id": SID},
    }
    return (json.dumps(h, separators=(",", ":")) + "\n").encode()


def event(t, code, data) -> bytes:
    return (json.dumps([t, code, data], separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def marker(**members) -> bytes:
    return json.dumps(members, separators=(",", ":"))


def sized_event(t: float, size: int) -> bytes:
    """An "o" event record of exactly `size` bytes."""
    prefix = event(t, "o", "")
    return event(t, "o", "y" * (size - len(prefix)))


def _basic_records() -> list:
    recs = [
        header(),
        event(0.5, "i", "ls\r"),
        event(0.6, "o", "\x1b]0;web-01\x07fichier-é.txt \x1b[1;31mred\x1b[0m\r\n"),
        event(0.7, "r", "132x43"),
        event(
            1.0,
            "m",
            marker(
                type="file-transfer",
                operation="write",
                path="/tmp/x",
                direction="upload",
                size=3,
                sha256="sha256:" + hashlib.sha256(b"abc").hexdigest(),
            ),
        ),
        event(
            1.1,
            "m",
            marker(type="port_forward.opened", direction="local", capability="port_forward_local", target="db:5432"),
        ),
        event(
            2.1,
            "m",
            marker(
                type="port_forward.closed",
                direction="local",
                capability="port_forward_local",
                target="db:5432",
                bytes_in=1,
                bytes_out=2,
                duration_secs=1.0,
            ),
        ),
        event(
            2.2,
            "m",
            marker(type="x11_forward.opened", direction="x11", capability="x11", target="x11 (from 127.0.0.1:6010)"),
        ),
        event(
            2.3,
            "m",
            marker(
                type="x11_forward.closed",
                direction="x11",
                capability="x11",
                target="x11 (from 127.0.0.1:6010)",
                bytes_in=0,
                bytes_out=0,
                duration_secs=0.5,
            ),
        ),
    ]
    # The last record spans frame boundaries; pad it so that a two-byte "Ω" straddles
    # the first boundary at 4096.
    before = len(b"".join(recs)) + len(b'[3.0,"o","')
    pad = (4095 - before) % 7
    recs.append(event(3.0, "o", "x" * pad + "Ωmega " * 1700))
    return recs


# ---------------------------------------------------------------- the manifest
class Manifest:
    def __init__(self, out_dir: str):
        self.out_dir, self.vectors, self.keys = out_dir, [], {}
        os.makedirs(os.path.join(out_dir, "objects"), exist_ok=True)

    def key(self, name: str, *, private=None, public_der=None, kid: bytes) -> None:
        entry = {}
        if private is not None:
            entry["private_pkcs8_der_hex"] = private.private_bytes(
                serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).hex()
            public_der = private.public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        entry["public_spki_der_hex"] = public_der.hex()
        entry["kid_hex"] = kid.hex()
        self.keys[name] = entry

    def add(self, name, group, description, obj, expected, *, reader_keys=("A",), cp_record=None):
        assert all(v["name"] != name for v in self.vectors), name
        v = {"name": name, "group": group, "description": description, "reader_keys": list(reader_keys)}
        if len(obj) <= INLINE_MAX:
            v["object_b64"] = base64.b64encode(obj).decode()
        else:
            v["object_file"] = f"objects/{name}.slrec"
            with open(os.path.join(self.out_dir, v["object_file"]), "wb") as f:
                f.write(obj)
        v.update(
            object_sha256_hex=hashlib.sha256(obj).hexdigest(),
            cp_record=cp_record,
            inputs=None,
            intermediates=None,
            expected=expected,
        )
        self.vectors.append(v)

    def add_check(self, name, group, description, kind, data):
        """A vector without an object, in the slrec-v2.md Section 16.2 form."""
        self.vectors.append({"name": name, "group": group, "description": description, "kind": kind, "data": data})

    def write(self) -> str:
        path = os.path.join(self.out_dir, "slrec2-vectors.json")
        with open(path, "w") as f:
            json.dump(
                {
                    "schema": "sessionlayer.recording.slrec2.vectors/v1",
                    "note": "Generated by the Documentation decrypt-tool tests; see slrec-v2.md Section 16.",
                    "generator": "examples/quickstart/tools/tests/slrec2_vectors.py",
                    "keys": self.keys,
                    "vectors": self.vectors,
                },
                f,
                indent=1,
            )
        return path


def outcome(
    structure, authenticity="unanchored", plaintexts=None, *, reason=None, error=None, index=None, field=None
) -> dict:
    e = {"structure": structure, "authenticity": authenticity, "authenticated": authenticity == "anchored"}
    if reason:
        e["incomplete_reason"] = reason
    if error:
        e["error"] = error
    if index is not None:
        e["error_frame_index"] = index
    if field:
        e["mismatch_field"] = field
    if structure != "invalid":
        p = b"".join(plaintexts)
        m, h = chain(p)
        e.update(
            data_frames=len(plaintexts),
            pt_len=len(p),
            chain_count=m,
            chain_head_hex=h.hex(),
            payload_sha256_hex=hashlib.sha256(p).hexdigest(),
        )
    return e


def _frames(obj: bytes):
    out, pos = [], HEADER_LEN
    while pos + 5 <= len(obj):
        n = struct.unpack_from(">I", obj, pos + 1)[0]
        out.append((pos, obj[pos], n))
        pos += 5 + n
    return out


def _set(obj, off, value):
    b = bytearray(obj)
    b[off] = value
    return bytes(b)


def _flip(obj, off):
    return _set(obj, off, obj[off] ^ 1)


def _reseal(obj, idx, typ, pt, data_key):
    pos, _, n = _frames(obj)[idx]
    c = AESGCM(data_key).encrypt(nonce(idx, typ), pt, aad(idx, typ))
    return obj[:pos] + bytes([typ]) + struct.pack(">I", len(c)) + c + obj[pos + 5 + n :]


def _slrec1(pk_r) -> bytes:
    """A pre-1.0 SLREC1 object, built the way the 0.0.x Gateway sealed one."""
    eph = ec.derive_private_key(12345, ec.SECP256R1())
    eph_pub = point(eph.public_key())
    kek = HKDF(hashes.SHA256(), 32, None, b"SessionLayer/recording/ECIES-P256-HKDF-SHA256/kek/v1" + eph_pub).derive(
        eph.exchange(ec.ECDH(), pk_r)
    )
    data_key, wrap_nonce = bytes(range(32)), bytes(12)
    wrapped = AESGCM(kek).encrypt(wrap_nonce, data_key, b"SessionLayer/recording/data-key-wrap/v1")
    obj = (
        b"SLREC1\x01\x00"
        + struct.pack(">H", len(eph_pub))
        + eph_pub
        + wrap_nonce
        + struct.pack(">H", len(wrapped))
        + wrapped
    )
    ct = AESGCM(data_key).encrypt(struct.pack(">4xQ", 0), header(), struct.pack(">Q", 0))
    return obj + struct.pack(">I", len(ct)) + ct


def _manual(sizes, w):
    """An object of DATA frames of the given plaintext sizes, sealed by a key holder under
    the header and data key of writer `w`."""
    body, payload, plaintexts = bytearray(w.sink.buf[:HEADER_LEN]), b"", []
    for i, size in enumerate(sizes):
        pt = (b"x" * (size - 1) + b"\n") if i == len(sizes) - 1 else b"x" * size
        c = AESGCM(w.data_key).encrypt(nonce(i, DATA), pt, aad(i, DATA))
        body += b"\x00" + struct.pack(">I", len(c)) + c
        payload += pt
        plaintexts.append(pt)
    m, h = chain(payload)
    trailer = b"\x00" + struct.pack(">QQ", len(payload), m) + h
    body += (
        b"\x01"
        + struct.pack(">I", 65)
        + AESGCM(w.data_key).encrypt(nonce(len(sizes), FINAL), trailer, aad(len(sizes), FINAL))
    )
    return bytes(body), plaintexts


def build(out_dir: str) -> str:
    """Writes the manifest and its object files into `out_dir`; returns the manifest path."""
    mf = Manifest(out_dir)
    a = ec.derive_private_key(
        int.from_bytes(hashlib.sha256(b"slrec2 test key A").digest(), "big") % P256_N, ec.SECP256R1()
    )
    b = ec.derive_private_key(
        int.from_bytes(hashlib.sha256(b"slrec2 test key B").digest(), "big") % P256_N, ec.SECP256R1()
    )
    pk_a, pk_b = a.public_key(), b.public_key()
    kid_a, kid_b = kid_of(pk_a), kid_of(pk_b)
    mf.key("A", private=a, kid=kid_a)
    mf.key("B", private=b, kid=kid_b)
    compressed = SPKI_COMPRESSED_PREFIX + pk_a.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint
    )
    mf.key("A-compressed", public_der=compressed, kid=kid_a)
    hpke_rfc = ec.derive_private_key(int(HPKE_RFC_ENTRY["skRm"], 16), ec.SECP256R1())
    mf.key("hpke-rfc", private=hpke_rfc, kid=kid_of(hpke_rfc.public_key()))
    mf.add_check(
        "kid-compressed-spki",
        "encoding",
        "A's point in a compressed SPKI maps to A's kid",
        "kid",
        {"key": "A-compressed", "kid_hex": kid_a.hex()},
    )

    recs = _basic_records()

    def write(records=recs, *, pk=pk_a, fail_after=None, flush_every=False, **kw):
        w = Writer(pk, recording_id=kw.pop("recording_id", RID), **kw)
        for j, r in enumerate(records):
            if fail_after is not None and j == fail_after:
                w.capture_failed()
            w.push(r)
            if flush_every:
                w.flush()
        obj, rec = w.finish()
        return obj, rec, w

    # ---- positive
    base, cp, wb = write()
    frames, n = _frames(base), wb.n
    p_base = wb.payload
    assert n >= 3 and base[44:46] == b"\x00\x41" and base[111:113] == b"\x00\x30"
    assert (p_base[4096] & 0xC0) == 0x80, "a multi-byte character spans the first frame boundary"
    mf.add(
        "complete-basic",
        "positive",
        "every event and marker kind; a record and a UTF-8 character span frame boundaries",
        base,
        outcome("complete", "anchored", wb.plaintexts),
        cp_record=cp,
    )
    mf.add(
        "complete-unanchored",
        "positive",
        "complete-basic without cp_record",
        base,
        outcome("complete", "unanchored", wb.plaintexts),
    )
    pad = (-len(b"".join(recs))) % 4096
    o, c, w = write(recs[:-1] + [recs[-1][:-1] + b" " * pad + b"\n"])
    assert len(w.payload) % 4096 == 0
    mf.add(
        "complete-exact-multiple",
        "positive",
        "|P| is a multiple of frame_pt_max",
        o,
        outcome("complete", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, c, w = write(rng=bytes([1]) * 32)
    mf.add(
        "complete-fpm-min",
        "positive",
        "frame_pt_max 4096 with a short last frame",
        o,
        outcome("complete", "anchored", w.plaintexts),
        cp_record=c,
    )
    big = [header(), b"x" * ((1 << 20) - len(header()) - 1) + b"\n"]
    o, c, w = write(big, fpm=1 << 20, budget=1 << 22)
    assert [len(x) for x in w.plaintexts] == [1 << 20]
    mf.add(
        "complete-fpm-max",
        "positive",
        "one DATA frame of exactly 2^20 bytes",
        o,
        outcome("complete", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, c, w = write([header()] + [b"z" * 4095 + b"\n"] * 257)
    assert w.n >= 257
    mf.add(
        "complete-many-frames",
        "positive",
        "more than 256 DATA frames",
        o,
        outcome("complete", "anchored", w.plaintexts),
        cp_record=c,
    )
    first = len(header())
    exact = [header(), sized_event(0.1, 4096 - first), sized_event(0.2, 4096), sized_event(0.3, 4096)]
    o, c, w = write(exact, budget=HEADER_LEN + FINAL_FRAME_LEN + 2 * (4096 + 21))
    assert w.status == TRUNCATED and w.payload.endswith(b"\n") and w.n == 2
    mf.add(
        "truncated-at-record-boundary",
        "positive",
        "the budget stops sealing where P ends in LF",
        o,
        outcome("truncated", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, c, w = write(budget=HEADER_LEN + FINAL_FRAME_LEN + (4096 + 21) + 21 + 7)
    assert w.status == TRUNCATED and len(w.payload) == 4103 and len(o) == w.budget
    mf.add(
        "truncated-mid-record",
        "positive",
        "the last DATA frame is the longest prefix that fits",
        o,
        outcome("truncated", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, c, w = write(budget=MIN_OBJECT_LEN)
    assert len(o) == MIN_OBJECT_LEN and w.n == 0
    mf.add(
        "truncated-zero-frames",
        "positive",
        "budget 231: header and FINAL only",
        o,
        outcome("truncated", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, c, w = write(fail_after=5)
    assert w.payload == b"".join(recs[:5])
    mf.add(
        "truncated-capture-failure",
        "positive",
        "capture fails after record 5; the flush keeps records 1 to 5",
        o,
        outcome("truncated", "anchored", w.plaintexts),
        cp_record=c,
    )
    for name, test in (
        ("ecdh-x-leading-zero", lambda sk: sk.exchange(ec.ECDH(), pk_a)[0] == 0),
        ("enc-x-leading-zero", lambda sk: point(sk.public_key())[1] == 0),
    ):
        for i in range(1 << 16):
            g = hashlib.sha256(name.encode() + i.to_bytes(4, "big")).digest()
            if test(derive_keypair(hedge(bytes([0x5A]) * 32, g, RID, 0)[1])):
                break
        o, c, w = write(rng=g)
        mf.add(
            name,
            "positive",
            "a leading zero byte that must be kept",
            o,
            outcome("complete", "anchored", w.plaintexts),
            cp_record=c,
        )
    o2, c2, w2 = write(counter=1)
    recs_other = [header(RID_OTHER)] + recs[1:]
    o3, c3, w3 = write(recs_other, recording_id=RID_OTHER)
    assert len({wb.data_key, w2.data_key, w3.data_key}) == 3 and len({base[46:111], o2[46:111], o3[46:111]}) == 3
    mf.add(
        "writer-hedge-counter",
        "positive",
        "writer-hedge: the same G with counter 1",
        o2,
        outcome("complete", "anchored", w2.plaintexts),
        cp_record=c2,
    )
    mf.add(
        "writer-hedge-recording-id",
        "positive",
        "writer-hedge: the same G with another recording ID",
        o3,
        outcome("complete", "anchored", w3.plaintexts),
        cp_record=c3,
    )

    # ---- HPKE
    sk_e = derive_keypair(bytes.fromhex(HPKE_RFC_ENTRY["ikmE"]))
    enc, ct = seal_base(
        hpke_rfc.public_key(),
        bytes.fromhex(HPKE_RFC_ENTRY["info"]),
        bytes.fromhex(HPKE_RFC_ENTRY["encryptions0"]["pt"]),
        sk_e,
    )
    assert enc.hex() == HPKE_RFC_ENTRY["enc"]
    mf.add_check(
        "hpke-rfc-keys",
        "hpke",
        "the RFC 9180 entry's keys and info, sealed with an empty aad",
        "hpke",
        {
            "key": "hpke-rfc",
            "enc_hex": enc.hex(),
            "ct_hex": ct.hex(),
            "info_hex": HPKE_RFC_ENTRY["info"],
            "pt_hex": HPKE_RFC_ENTRY["encryptions0"]["pt"],
            "shared_secret_hex": HPKE_RFC_ENTRY["shared_secret"],
            "key_hex": HPKE_RFC_ENTRY["key"],
            "base_nonce_hex": HPKE_RFC_ENTRY["base_nonce"],
        },
    )

    # ---- header (mutations of complete-basic, no cp_record)
    def invalid(error, index=None):
        return outcome("invalid", error=error, index=index)

    mf.add("empty-object", "header", "zero bytes", b"", invalid("unsupported_format"))
    mf.add("magic-slrec1", "header", "a pre-1.0 SLREC1 object", _slrec1(pk_a), invalid("unsupported_format"))
    mf.add("magic-other", "header", "magic SLREC3", b"SLREC3" + base[6:], invalid("unsupported_format"))
    for value in (0x00, 0x02, 0xFF):
        mf.add(f"alg-{value:02x}", "header", f"alg {value}", _set(base, 6, value), invalid("unsupported_alg"))
    for value in (0x01, 0x80):
        mf.add(
            f"flags-{value:02x}", "header", f"flags 0x{value:02x}", _set(base, 7, value), invalid("unsupported_flags")
        )
    mf.add(
        "fpm-low",
        "header",
        "frame_pt_max 4095",
        base[:8] + struct.pack(">I", 4095) + base[12:],
        invalid("malformed_header"),
    )
    mf.add(
        "fpm-over",
        "header",
        "frame_pt_max 2^20 + 1",
        base[:8] + struct.pack(">I", (1 << 20) + 1) + base[12:],
        invalid("malformed_header"),
    )
    mf.add("header-short", "header", "the first 160 bytes", base[:160], invalid("malformed_header"))
    mf.add(
        "enc-len-64", "header", "enc_len 64", base[:44] + struct.pack(">H", 64) + base[46:], invalid("malformed_header")
    )
    mf.add("enc-compressed-prefix", "header", "enc[0] = 0x02", _set(base, 46, 2), invalid("malformed_header"))
    unc = point(wb.sk_e.public_key())
    hybrid = bytes([6 + (unc[64] & 1)]) + unc[1:]
    prefix = base[:46] + hybrid + base[111:113]
    _, wrapped_h = seal_base(pk_a, INFO_LABEL + hashlib.sha256(prefix).digest(), wb.data_key, wb.sk_e, enc=hybrid)
    mf.add(
        "eph-hybrid-prefix",
        "header",
        "sealed over a hybrid-form enc (0x06/0x07)",
        prefix + wrapped_h + base[HEADER_LEN:],
        invalid("malformed_header"),
    )
    y0 = bytes.fromhex("66485c780e2f83d72433bd5d84a06bb6541c2af31dae871728bf856a174f93f4")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + bytes(32) + y0)
    mf.add(
        "eph-x-plus-p",
        "header",
        "the point x = 0 with X written as p",
        base[:46] + b"\x04" + P256_P.to_bytes(32, "big") + y0 + base[111:],
        invalid("malformed_header"),
    )
    off_curve = _flip(base, 47 + 31)
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), off_curve[46:111])
        raise AssertionError("enc-off-curve is on the curve")
    except ValueError:
        pass
    mf.add("enc-off-curve", "header", "one bit of X(pkE) flipped", off_curve, invalid("malformed_header"))
    mf.add(
        "enc-zero-point",
        "header",
        "enc = 04 || 0^64",
        base[:46] + b"\x04" + bytes(64) + base[111:],
        invalid("malformed_header"),
    )
    mf.add(
        "wrap-len-47",
        "header",
        "wrap_len 47",
        base[:111] + struct.pack(">H", 47) + base[113:],
        invalid("malformed_header"),
    )

    # ---- key
    mf.add("kid-unknown", "key", "complete-basic read with key B only", base, invalid("unknown_key"), reader_keys=["B"])
    mf.add(
        "kid-relabelled",
        "key",
        "kid replaced with B's",
        base[:12] + kid_b + base[44:],
        invalid("header_auth_failed"),
        reader_keys=["B"],
    )
    e_dual = derive_keypair(b"dual" * 8)
    enc_d = point(e_dual.public_key())
    pre = MAGIC + b"\x01\x00" + struct.pack(">I", 4096) + kid_a + b"\x00\x41" + enc_d + b"\x00\x30"
    info = INFO_LABEL + hashlib.sha256(pre).digest()
    k_a, n_a = hpke_key_schedule(e_dual.exchange(ec.ECDH(), pk_a), enc_d, point(pk_a), info)
    k_b, n_b = hpke_key_schedule(e_dual.exchange(ec.ECDH(), pk_b), enc_d, point(pk_b), info)
    wrapped_d = collide(k_a, n_a, k_b, n_b, b"", bytes(range(32)), 1)
    dk_a, dk_b = AESGCM(k_a).decrypt(n_a, wrapped_d, b""), AESGCM(k_b).decrypt(n_b, wrapped_d, b"")
    assert dk_a != dk_b
    ks_a = AESGCM(dk_a).encrypt(nonce(0, DATA), bytes(48), aad(0, DATA))[:48]  # the keystream
    want = b'{"version":2}\n[0' + bytes(16) + b" " * 15 + b"\n"
    ct0 = (int.from_bytes(want, "big") ^ int.from_bytes(ks_a, "big")).to_bytes(48, "big")
    frame0 = collide(dk_a, nonce(0, DATA), dk_b, nonce(0, DATA), aad(0, DATA), ct0, 1)
    pt_a = AESGCM(dk_a).decrypt(nonce(0, DATA), frame0, aad(0, DATA))
    assert AESGCM(dk_b).decrypt(nonce(0, DATA), frame0, aad(0, DATA)) != pt_a and pt_a.endswith(b"\n")
    m, h = chain(pt_a)
    trailer = b"\x00" + struct.pack(">QQ", len(pt_a), m) + h
    dual = (
        pre
        + wrapped_d
        + b"\x00"
        + struct.pack(">I", len(frame0))
        + frame0
        + b"\x01"
        + struct.pack(">I", 65)
        + AESGCM(dk_a).encrypt(nonce(1, FINAL), trailer, aad(1, FINAL))
    )
    mf.add(
        "kid-dual-wrap",
        "key",
        "opens under A and, ignoring kid, under B; read with B",
        dual,
        invalid("unknown_key"),
        reader_keys=["B"],
    )
    mf.add(
        "kid-dual-wrap-a-b",
        "key",
        "kid-dual-wrap read with A and B: identical to A alone",
        dual,
        outcome("complete", "unanchored", [pt_a]),
        reader_keys=["A", "B"],
    )
    mf.add("kid-dual-wrap-a", "key", "kid-dual-wrap read with A", dual, outcome("complete", "unanchored", [pt_a]))
    mf.add(
        "fpm-in-range-edited",
        "key",
        "frame_pt_max 4096 -> 4097",
        base[:8] + struct.pack(">I", 4097) + base[12:],
        invalid("header_auth_failed"),
    )
    mf.add(
        "wrapped-key-flipped", "key", "one bit of wrapped_key flipped", _flip(base, 120), invalid("header_auth_failed")
    )
    other_point = point(ec.derive_private_key(777, ec.SECP256R1()).public_key())
    mf.add(
        "eph-substituted",
        "key",
        "enc replaced by another valid point",
        base[:46] + other_point + base[111:],
        invalid("header_auth_failed"),
    )
    negated = b"\x04" + unc[1:33] + (P256_P - int.from_bytes(unc[33:], "big")).to_bytes(32, "big")
    mf.add(
        "eph-negated",
        "key",
        "enc replaced by -pkE (same ECDH x-coordinate)",
        base[:46] + negated + base[111:],
        invalid("header_auth_failed"),
    )

    # ---- frame
    (p0, _, l0), (p1, _, l1), pf = frames[0], frames[1], frames[-1][0]
    mf.add(
        "data-ct-flipped",
        "frame",
        "one ciphertext bit of frame 1 flipped",
        _flip(base, p1 + 5),
        invalid("frame_auth_failed", 1),
    )
    mf.add(
        "data-tag-flipped",
        "frame",
        "one tag bit of frame 0 flipped",
        _flip(base, p0 + 5 + l0 - 1),
        invalid("frame_auth_failed", 0),
    )
    f0, f1 = base[p0:p1], base[p1 : p1 + 5 + l1]
    mf.add(
        "frames-swapped",
        "frame",
        "frames 0 and 1 exchanged",
        base[:p0] + f1 + f0 + base[p1 + 5 + l1 :],
        invalid("frame_auth_failed", 0),
    )
    mf.add(
        "frame-duplicated",
        "frame",
        "frame 1 repeated",
        base[: p1 + 5 + l1] + f1 + base[p1 + 5 + l1 :],
        invalid("frame_auth_failed", 2),
    )
    mf.add(
        "frame-deleted", "frame", "frame 1 removed", base[:p1] + base[p1 + 5 + l1 :], invalid("frame_auth_failed", 1)
    )
    trailer_base = AESGCM(wb.data_key).decrypt(nonce(n, FINAL), base[pf + 5 :], aad(n, FINAL))
    skipped = (
        base[:pf]
        + b"\x01"
        + struct.pack(">I", 65)
        + AESGCM(wb.data_key).encrypt(nonce(n + 1, FINAL), trailer_base, aad(n + 1, FINAL))
    )
    mf.add("index-skipped", "frame", "FINAL re-sealed at index n + 1", skipped, invalid("frame_auth_failed", n))
    oth, _, _ = write(rng=bytes(32))
    q = _frames(oth)[1]
    mf.add(
        "frame-from-other-object",
        "frame",
        "frame 1 from another object sealed to A",
        base[:p1] + oth[q[0] : q[0] + 5 + q[2]] + base[p1 + 5 + l1 :],
        invalid("frame_auth_failed", 1),
    )
    o49, _, _ = write([b"x" * 48 + b"\n"], rng=bytes([2]) * 32)
    g49 = _frames(o49)
    assert g49[0][2] == FINAL_CT_LEN
    mf.add(
        "type-data-to-final-same-size",
        "frame",
        "a 49-byte DATA frame typed FINAL",
        _set(o49, g49[0][0], 1),
        invalid("frame_auth_failed", 0),
    )
    mf.add(
        "type-final-to-data-same-size",
        "frame",
        "the FINAL frame typed DATA",
        _set(o49, g49[1][0], 0),
        invalid("frame_auth_failed", 1),
    )
    mf.add(
        "type-data-to-final-size",
        "frame",
        "frame 0 typed FINAL (ct_len 4112)",
        _set(base, p0, 1),
        invalid("malformed_frame", 0),
    )
    mf.add("type-unknown", "frame", "frame 0 typed 0x02", _set(base, p0, 2), invalid("malformed_frame", 0))
    mf.add(
        "data-empty",
        "frame",
        "frame 0 re-sealed empty",
        _reseal(base, 0, DATA, b"", wb.data_key),
        invalid("malformed_frame", 0),
    )
    mf.add(
        "data-ct-len-over",
        "frame",
        "ct_len frame_pt_max + 17",
        base[: p0 + 1] + struct.pack(">I", 4096 + 17) + base[p0 + 5 :],
        invalid("malformed_frame", 0),
    )
    mf.add(
        "data-ct-len-huge",
        "frame",
        "ct_len 0xFFFFFFFF",
        base[: p0 + 1] + b"\xff\xff\xff\xff" + base[p0 + 5 :],
        invalid("malformed_frame", 0),
    )
    mf.add(
        "final-ct-len-64",
        "frame",
        "FINAL ct_len 64",
        base[: pf + 1] + struct.pack(">I", 64) + base[pf + 5 :],
        invalid("malformed_frame", n),
    )
    mf.add("trailing-byte", "frame", "one 0x00 byte appended", base + b"\x00", invalid("trailing_data", n))
    mf.add("two-finals", "frame", "the FINAL frame appended again", base + base[pf:], invalid("trailing_data", n))
    mf.add_check(
        "frame-nonces",
        "frame",
        "nonce and aad derivations",
        "nonce-table",
        [
            {"index": i, "type": t, "nonce_hex": nonce(i, t).hex(), "aad_hex": aad(i, t).hex()}
            for i in (0, 255, 256, 65536, 1 << 32, (1 << 34) - 1)
            for t in (DATA, FINAL)
        ],
    )
    at = 65536 + 17
    assert at == -(-at // 4096) + 65536
    o, pts = _manual([1] * at, wb)
    mf.add(
        "frame-count-at-bound",
        "frame",
        "65553 one-byte DATA frames, exactly at the bound",
        o,
        outcome("complete", "unanchored", pts),
    )
    o, _ = _manual([1] * (at + 1), wb)
    mf.add(
        "frame-count-over-bound",
        "frame",
        "65554 one-byte DATA frames, one over the bound",
        o,
        invalid("malformed_frame", at),
    )
    o, pts = _manual([4096] * 3 + [1] * 65536 + [5], wb)
    mf.add(
        "frame-count-full-plus-allowance",
        "frame",
        "3 full frames, 65536 one-byte frames, a 5-byte frame",
        o,
        outcome("complete", "unanchored", pts),
    )

    # ---- incomplete
    pts_all = wb.plaintexts
    mf.add(
        "missing-final",
        "incomplete",
        "FINAL frame removed",
        base[:pf],
        outcome("incomplete", "unanchored", pts_all, reason="missing_final"),
    )
    mf.add(
        "missing-final-with-record",
        "incomplete",
        "missing-final with complete-basic's record",
        base[:pf],
        outcome("incomplete", "mismatch", pts_all, reason="missing_final", field="byte_len"),
        cp_record=cp,
    )
    mf.add(
        "cut-in-final",
        "incomplete",
        "cut 3 bytes into the FINAL frame",
        base[: pf + 3],
        outcome("incomplete", "unanchored", pts_all, reason="partial_frame"),
    )
    mf.add(
        "cut-in-data",
        "incomplete",
        "cut 7 bytes into frame 1",
        base[: p1 + 7],
        outcome("incomplete", "unanchored", pts_all[:1], reason="partial_frame"),
    )
    mf.add(
        "header-only",
        "incomplete",
        "the first 161 bytes",
        base[:HEADER_LEN],
        outcome("incomplete", "unanchored", [], reason="missing_final"),
    )
    forged, _, wf = write(
        [header(), event(1.0, "i", "sudo cat /etc/shadow\r"), event(1.2, "o", "root:$6$...\r\n" * 600)],
        rng=bytes([7]) * 32,
    )
    assert wf.n >= 2
    last = _frames(forged)[-2][0]
    mf.add(
        "incomplete-forged",
        "incomplete",
        "forged from pkA, cut inside its last DATA frame",
        forged[: last + 9],
        outcome("incomplete", "unanchored", wf.plaintexts[:-1], reason="partial_frame"),
    )

    # ---- trailer (FINAL re-sealed by a key holder)
    m_base = chain(p_base)[0]
    for name, trailer, error in (
        ("trailer-status-02", b"\x02" + trailer_base[1:], "malformed_trailer"),
        (
            "trailer-pt-len",
            trailer_base[:1] + struct.pack(">Q", len(p_base) + 1) + trailer_base[9:],
            "trailer_mismatch",
        ),
        ("trailer-chain-count", trailer_base[:9] + struct.pack(">Q", m_base + 1) + trailer_base[17:], "chain_mismatch"),
        ("trailer-chain-head", trailer_base[:17] + bytes(32), "chain_mismatch"),
    ):
        mf.add(
            name,
            "trailer",
            "FINAL re-sealed with a wrong trailer field",
            _reseal(base, n, FINAL, trailer, wb.data_key),
            invalid(error),
        )
    w5 = Writer(pk_a, recording_id=RID, rng=bytes([5]) * 32)
    w5.push(header() + b'[1.0,"o","x"]')
    o5, _ = w5.finish()
    k5 = len(_frames(o5)) - 1
    t5 = AESGCM(w5.data_key).decrypt(nonce(k5, FINAL), o5[_frames(o5)[-1][0] + 5 :], aad(k5, FINAL))
    assert t5[0] == COMPLETE
    mf.add(
        "trailer-complete-partial-record",
        "trailer",
        "COMPLETE over a payload that does not end with LF",
        _reseal(o5, k5, FINAL, t5, w5.data_key),
        invalid("trailer_mismatch"),
    )

    # ---- anchor
    forged_same, _, wfs = write([header()] + [r.replace(b"ls", b"rm") for r in recs[1:]], rng=bytes([9]) * 32)
    assert len(forged_same) == len(base) and forged_same != base
    mf.add(
        "forged-same-length",
        "anchor",
        "a forgery from pkA as long as complete-basic, with its record",
        forged_same,
        outcome("complete", "mismatch", wfs.plaintexts, field="content_digest"),
        cp_record=cp,
    )
    mf.add(
        "forged-unanchored",
        "anchor",
        "the same forgery, no record",
        forged_same,
        outcome("complete", "unanchored", wfs.plaintexts),
    )
    rec = dict(cp, status="recording", contentDigest="", sizeBytes=0, hashChainHead="")
    mf.add(
        "record-no-digest",
        "anchor",
        "a record of status recording, without contentDigest",
        base,
        outcome("complete", "no_anchor", wb.plaintexts),
        cp_record=rec,
    )
    for name, change, field in (
        ("record-byte-len", {"sizeBytes": cp["sizeBytes"] - 1}, "byte_len"),
        ("record-container-format", {"containerFormat": "slrec3"}, "container_format"),
        ("record-status", {"status": "truncated"}, "status"),
        ("record-chain-head", {"hashChainHead": "sha256:" + "00" * 32}, "hash_chain_head"),
        ("record-kid", {"kid": kid_b.hex()}, "kid"),
        ("record-recording-id", {"id": "00000000-0000-4000-8000-000000000001"}, "recording_id"),
    ):
        mf.add(
            name,
            "anchor",
            f"cp_record changed: {', '.join(change)}",
            base,
            outcome("complete", "mismatch", wb.plaintexts, field=field),
            cp_record=dict(cp, **change),
        )
    mf.add(
        "record-status-failed",
        "anchor",
        "cp_record status failed, with the true digest",
        base,
        outcome("complete", "anchored", wb.plaintexts),
        cp_record=dict(cp, status="failed"),
    )
    o, c, w = write([b'{"version":2,"width":80,"height":24,"timestamp":1}\n'] + recs[1:])
    mf.add(
        "record-payload-without-id",
        "anchor",
        "a header record without sessionlayer",
        o,
        outcome("complete", "mismatch", w.plaintexts, field="recording_id"),
        cp_record=c,
    )
    dup = (
        b'{"version":2,"width":80,"height":24,"timestamp":1,"sessionlayer":{"recording_id":"r-other",'
        b'"recording_id":"' + RID.encode() + b'","session_id":"' + SID.encode() + b'"}}\n'
    )
    assert json.loads(dup)["sessionlayer"]["recording_id"] == RID
    o, c, w = write([dup] + recs[1:])
    mf.add(
        "record-header-duplicate-id",
        "anchor",
        "recording_id twice in the header record, the record's own id last",
        o,
        outcome("complete", "mismatch", w.plaintexts, field="recording_id"),
        cp_record=c,
    )

    # ---- local: header records that are not R1/R3 conforming JSON. Step 6 cannot read a
    # recording ID from them, so each is MISMATCH(recording_id) under its own true record.
    # A reader that strips a BOM, accepts NaN or Infinity, decodes leniently (surrogates,
    # UTF-16) or treats a placeholder string as "no header" would call these anchored.
    hdr = header()
    timestamp = b'"timestamp":1700000000'
    header_cases = (
        ("local-header-bom", "a UTF-8 byte-order mark before the header record (R1)", b"\xef\xbb\xbf" + hdr, False),
        ("local-header-nan", "timestamp NaN: not RFC 8259 JSON", hdr.replace(timestamp, b'"timestamp":NaN'), False),
        (
            "local-header-infinity",
            "timestamp Infinity: not RFC 8259 JSON",
            hdr.replace(timestamp, b'"timestamp":Infinity'),
            False,
        ),
        (
            "local-header-negative-infinity",
            "timestamp -Infinity: not RFC 8259 JSON",
            hdr.replace(timestamp, b'"timestamp":-Infinity'),
            False,
        ),
        (
            "local-header-invalid-utf8",
            "a 0xFF byte in a header string (RFC 3629)",
            hdr.replace(b'"height":24', b'"height":24,"note":"\xff"'),
            False,
        ),
        (
            "local-header-encoded-surrogate",
            "a UTF-8-encoded surrogate (ED A0 80) in a header string (RFC 3629)",
            hdr.replace(b'"height":24', b'"height":24,"note":"\xed\xa0\x80"'),
            False,
        ),
        (
            "local-header-utf16",
            "the header record in UTF-16LE with a byte-order mark",
            b"\xff\xfe" + hdr[:-1].decode().encode("utf-16-le") + b"\n",
            False,
        ),
        (
            "local-header-recording-id-placeholder",
            'recording_id "<n/a>", compared like any other value',
            header("<n/a>"),
            False,
        ),
        (
            "local-header-large-exponent",
            "timestamp 1e400: a valid RFC 8259 number, outside double range",
            hdr.replace(timestamp, b'"timestamp":1e400'),
            True,
        ),
    )
    for name, description, first, anchored in header_cases:
        o, c, w = write([first, event(0.5, "o", "hi\r\n")], rng=hashlib.sha256(name.encode()).digest())
        expected = (
            outcome("complete", "anchored", w.plaintexts)
            if anchored
            else outcome("complete", "mismatch", w.plaintexts, field="recording_id")
        )
        mf.add(name, "local", description, o, expected, cp_record=c)
    # A header record nested deeper than any Python's JSON parser goes. It is valid JSON with
    # the right recording ID, so the reader must report its own limit (Section 10.8), not a
    # mismatch: INVALID(limit_exceeded) with the authenticity the digest established.
    depth = 1_000_000
    nested = hdr.replace(b'"height":24', b'"height":24,"nest":' + b"[" * depth + b"]" * depth)
    o, c, w = write([nested, event(0.5, "o", "hi\r\n")], rng=hashlib.sha256(b"nest").digest())
    mf.add(
        "local-header-nesting-limit",
        "local",
        "a header record nested 10^6 deep: the parser's limit, reported as limit_exceeded",
        o,
        outcome("invalid", "anchored", error="limit_exceeded"),
        cp_record=c,
    )
    o, c, w = write(budget=MIN_OBJECT_LEN + FRAME_HEADER_LEN + TAG_LEN + 50)
    assert w.status == TRUNCATED and len(w.payload) == 50 and b"\n" not in w.payload
    mf.add(
        "local-truncated-inside-header",
        "local",
        "TRUNCATED inside the header record: step 6 does not apply",
        o,
        outcome("truncated", "anchored", w.plaintexts),
        cp_record=c,
    )

    # ---- writer (Section 9.4), read as ordinary vectors
    appends = len(frames) + 1  # the header, the DATA frames, then FINAL
    for name, sink, structure in (
        ("writer-data-refused", Sink(3, "refused"), "truncated"),
        ("writer-data-partial", Sink(4, "partial"), "truncated"),
        ("writer-final-refused", Sink(appends, "refused", 3), "complete"),
        ("writer-unrestorable", Sink(3, "unrestorable"), "truncated"),
        ("writer-final-unrestorable", Sink(appends, "unrestorable"), "complete"),
    ):
        o, c, w = write(sink=sink)
        assert o is not None and (structure == "truncated") == (w.status == TRUNCATED)
        if structure == "complete":
            assert o == base, name
        mf.add(
            name,
            "writer",
            "an object written through a failing sink",
            o,
            outcome(structure, "anchored", w.plaintexts),
            cp_record=c,
        )
    o, c, _ = write(sink=Sink(3, "unreadable"))
    assert o is None and c["status"] == "failed" and c["contentDigest"] == "", "writer-unreadable"
    o, c, w = write(flush_every=True)
    assert w.payload == p_base and w.n > n
    mf.add(
        "writer-flush",
        "writer",
        "a timer flush after every record",
        o,
        outcome("complete", "anchored", w.plaintexts),
        cp_record=c,
    )
    o, _, _ = write(pk=serialization.load_der_public_key(compressed))
    assert o == base, "writer-from-compressed"

    # ---- local: outcomes the spec cases do not reach, for the exit statuses of 10.6
    truncated = _vector(mf, "truncated-mid-record")
    mf.add(
        "local-truncated-unanchored",
        "local",
        "truncated-mid-record without its record",
        base64.b64decode(truncated["object_b64"]),
        _unanchored(truncated["expected"]),
    )
    mf.add(
        "local-alg-02-with-record",
        "local",
        "alg-02 with complete-basic's record: MISMATCH wins the exit status",
        _set(base, 6, 2),
        outcome("invalid", "mismatch", error="unsupported_alg", field="content_digest"),
        cp_record=cp,
    )
    mf.add(
        "local-truncated-no-anchor",
        "local",
        "truncated-mid-record with a record without contentDigest",
        base64.b64decode(truncated["object_b64"]),
        dict(_unanchored(truncated["expected"]), authenticity="no_anchor"),
        cp_record={"id": RID, "status": "recording"},
    )
    return mf.write()


def _vector(mf: Manifest, name: str) -> dict:
    return next(v for v in mf.vectors if v["name"] == name)


def _unanchored(expected: dict) -> dict:
    return dict(expected, authenticity="unanchored", authenticated=False)


if __name__ == "__main__":
    import sys

    print(build(sys.argv[1]))
