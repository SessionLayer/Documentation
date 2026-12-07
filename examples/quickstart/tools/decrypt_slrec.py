#!/usr/bin/env python3
"""Decrypt and verify a SessionLayer session recording (SLREC2).

This is a reader of the SLREC2 container, `contracts/recording/slrec-v2.md` in
SessionLayer/Contracts (Section 10, anchor profile slrec2-anchor/1). It opens the
object with the customer recording private key whose key ID (`kid`) the object
names, checks every frame and the authenticated FINAL frame, and, given the
Control Plane record of the recording (`GET /v1/recordings/{recordingId}`, or an
export's `.record.json`), checks that the object is the one the Control Plane
recorded. Only that last check makes a recording authenticated: anyone holding
the customer PUBLIC key can build an object that decrypts cleanly.

The decrypted asciicast v2 payload goes to standard output, the verdicts to
standard error. The payload is written only for a COMPLETE or TRUNCATED object
that does not contradict the record. With --forensic, an INCOMPLETE object (one
that ends without its FINAL frame, such as a spool file the Gateway kept in
quarantine after a crash) also has its prefix written: only DATA frames that
decrypted and verified, in order, up to the last complete record (Section 10.5).
It is labelled INCOMPLETE and, unless the record anchors it, NOT AUTHENTICATED,
and it exits 9, never 0.

The object is read from its path once, into a private temporary copy in TMPDIR
(ciphertext only), and every check runs on that copy before anything is written,
so TMPDIR needs room for one copy of the object.

Exit status (Section 10.6, first matching row wins):

   5  the object does not match the Control Plane record (MISMATCH)
   6  unsupported format, alg or flags; an SLREC1 object is the pre-1.0 format
   7  none of the keys given has the object's kid
   1  any other structure failure (INVALID)
   4  INCOMPLETE: the object ends without its FINAL frame; nothing is written
   9  INCOMPLETE, and --forensic wrote its verified prefix
   8  TRUNCATED, not authenticated
   3  TRUNCATED and authenticated: capture stopped before the session ended
   2  COMPLETE, not authenticated
   0  COMPLETE and authenticated; or COMPLETE and not authenticated with
      --allow-unanchored
  64  usage error, or a key, object or record that cannot be read
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_der_private_key,
    load_pem_private_key,
)

# Section 3. MAX_OBJECT_LEN is read at call time, so a test can lower it.
MAGIC = b"SLREC2"
HEADER_LEN = 161
INFO_END = 113
ENC_LEN = 65
WRAP_LEN = 48
FRAME_HEADER_LEN = 5
TAG_LEN = 16
TRAILER_LEN = 49
FINAL_CT_LEN = TRAILER_LEN + TAG_LEN
FRAME_PT_MAX_MIN = 4096
FRAME_PT_MAX_MAX = 1 << 20
MIN_AVG = 4096
FLUSH_ALLOWANCE = 65536
MAX_OBJECT_LEN = 1 << 38
DATA, FINAL = 0x00, 0x01
COMPLETE, TRUNCATED = 0x00, 0x01
INFO_LABEL = b"SessionLayer/recording/SLREC2"
SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
P256_P = 2**256 - 2**224 + 2**192 + 2**96 - 1
ANCHOR_PROFILE = "slrec2-anchor/1"
RECORD_SCHEMA = "sessionlayer.recording.record/v1"
DEFAULT_KEY = "/keys/customer_key.pem"

EXIT_USAGE = 64
EXIT_FORENSIC = 9


class UsageError(Exception):
    """Bad arguments, or a key, object or record that cannot be read."""


class Invalid(Exception):
    """A structure check failed: `code` is a Section 11.1 code."""

    def __init__(self, code: str, index: int | None = None, detail: str = ""):
        super().__init__(code)
        self.code, self.index, self.detail = code, index, detail


class _LimitExceeded(Exception):
    pass


# --------------------------------------------------------------------------------------
# HPKE (RFC 9180), base mode, DHKEM(P-256, HKDF-SHA256), HKDF-SHA256, AES-256-GCM.
# Built from HKDF, ECDH and AES-GCM so that it can take the empty `aad` of Section 6.1
# and be checked value by value against the RFC 9180 test vectors (Section 6.5).

_KEM_SUITE = b"KEM\x00\x10"
_HPKE_SUITE = b"HPKE\x00\x10\x00\x01\x00\x02"


def _labeled_extract(suite: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
    # HKDF-Extract is HMAC-SHA256 keyed with the salt; an empty salt is HashLen zeros.
    return hmac.new(salt, b"HPKE-v1" + suite + label + ikm, hashlib.sha256).digest()


def _labeled_expand(suite: bytes, prk: bytes, label: bytes, info: bytes, length: int) -> bytes:
    labeled_info = length.to_bytes(2, "big") + b"HPKE-v1" + suite + label + info
    return HKDFExpand(hashes.SHA256(), length, labeled_info).derive(prk)


def hpke_context(enc: bytes, sk_r: ec.EllipticCurvePrivateKey, info: bytes):
    """Decap and the base-mode key schedule: returns (shared_secret, key, base_nonce)."""
    dh = sk_r.exchange(ec.ECDH(), decode_enc(enc))
    eae_prk = _labeled_extract(_KEM_SUITE, b"", b"eae_prk", dh)
    kem_context = enc + _point(sk_r.public_key())
    shared_secret = _labeled_expand(_KEM_SUITE, eae_prk, b"shared_secret", kem_context, 32)
    psk_id_hash = _labeled_extract(_HPKE_SUITE, b"", b"psk_id_hash", b"")
    info_hash = _labeled_extract(_HPKE_SUITE, b"", b"info_hash", info)
    context = b"\x00" + psk_id_hash + info_hash
    secret = _labeled_extract(_HPKE_SUITE, shared_secret, b"secret", b"")
    key = _labeled_expand(_HPKE_SUITE, secret, b"key", context, 32)
    base_nonce = _labeled_expand(_HPKE_SUITE, secret, b"base_nonce", context, 12)
    return shared_secret, key, base_nonce


def hpke_open(enc: bytes, sk_r, info: bytes, ct: bytes, aad: bytes = b"") -> bytes:
    """Single-shot OpenBase (sequence number 0). Raises InvalidTag when the open fails."""
    _, key, base_nonce = hpke_context(enc, sk_r, info)
    return AESGCM(key).decrypt(base_nonce, ct, aad)


# --------------------------------------------------------------------------------------
# Keys (Section 4)


def _point(public_key) -> bytes:
    return public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def kid_of(public_key) -> bytes:
    """SHA-256 of CANONICAL_SPKI, rebuilt from the decoded point (Section 4.2)."""
    return hashlib.sha256(SPKI_PREFIX + _point(public_key)).digest()


def decode_enc(enc: bytes) -> ec.EllipticCurvePublicKey:
    """Section 5.2: the 0x04 prefix and the coordinate ranges are checked here, because
    the library also accepts the hybrid form; the library then checks the curve."""
    if len(enc) != ENC_LEN or enc[0] != 0x04:
        raise ValueError("enc is not an uncompressed point (prefix 0x04)")
    if int.from_bytes(enc[1:33], "big") >= P256_P or int.from_bytes(enc[33:], "big") >= P256_P:
        raise ValueError("an enc coordinate is not below the field prime")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), enc)


def load_key(path: str) -> ec.EllipticCurvePrivateKey:
    data = _read_file(path, "key")
    try:
        if b"-----BEGIN" in data:
            key = load_pem_private_key(data, password=None)
        else:
            key = load_der_private_key(data, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as e:
        raise UsageError(f"{path}: not an unencrypted PEM or DER private key ({e})") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise UsageError(f"{path}: not a P-256 key; the customer recording key is NIST P-256")
    return key


def frame_nonce(index: int, frame_type: int) -> bytes:
    return bytes(3) + index.to_bytes(8, "big") + bytes([frame_type])


def frame_aad(index: int, frame_type: int) -> bytes:
    return index.to_bytes(8, "big") + bytes([frame_type])


# --------------------------------------------------------------------------------------
# Reader (Section 10)


class Chain:
    """Section 8: H_k = SHA-256(H_(k-1) || r_k) over LF-terminated records, fed in pieces.
    A trailing partial record is left out."""

    def __init__(self):
        self.head, self.count, self._record = bytes(32), 0, None

    def update(self, data: bytes) -> None:
        start = 0
        while start < len(data):
            if self._record is None:
                self._record = hashlib.sha256(self.head)
            end = data.find(b"\n", start)
            if end < 0:
                self._record.update(data[start:])
                return
            self._record.update(data[start : end + 1])
            self.head, self.count, self._record = self._record.digest(), self.count + 1, None
            start = end + 1


class _Counted:
    """Reads the object, counting and hashing every byte; stops once the count exceeds
    `limit` (Section 10.7), so neither a huge object nor a growing file is read to the end."""

    def __init__(self, f, limit: int):
        self.f, self.limit, self.count, self.sha = f, limit, 0, hashlib.sha256()

    def read(self, n: int) -> bytes:
        data = self.f.read(n)
        self.count += len(data)
        if self.count > self.limit:
            raise _LimitExceeded
        self.sha.update(data)
        return data


@dataclass
class Verdict:
    structure: str = ""  # complete | truncated | incomplete | invalid
    incomplete_reason: str = ""  # missing_final | partial_frame
    error: str = ""  # a Section 11.1 code
    error_index: int | None = None
    detail: str = ""
    authenticity: str = ""  # anchored | unanchored | no_anchor | mismatch
    mismatch_field: str = ""
    kid: bytes | None = None
    frame_pt_max: int | None = None
    data_frames: int = 0
    pt_len: int = 0
    chain_count: int = 0
    chain_head: bytes = bytes(32)
    payload_sha256: bytes = b""
    object_sha256: bytes = b""
    object_len: int = 0
    file_size: int = 0
    first_record: bytes | None = None
    record_status: str = ""

    @property
    def presentable(self) -> bool:
        return self.structure in ("complete", "truncated") and self.authenticity != "mismatch"

    @property
    def forensic_prefix(self) -> bool:
        """An INCOMPLETE object whose prefix --forensic may write (Section 10.5)."""
        return self.structure == "incomplete" and self.authenticity != "mismatch"


def _scan(src: _Counted, keyring: dict, v: Verdict, emit=None, keep_first_record=False) -> None:
    """Steps 1 to 5 of Section 10.3, in their normative order, over a stream. Never
    holds more than one frame; passes each authenticated DATA plaintext to `emit`."""
    head = src.read(HEADER_LEN)
    # 1. Size and magic (the size is counted while streaming).
    if len(head) < 6 or head[:6] != MAGIC:
        pre_1_0 = head[:6] == b"SLREC1"
        raise Invalid("unsupported_format", detail="SLREC1" if pre_1_0 else "")
    if len(head) >= 44:
        v.frame_pt_max, v.kid = int.from_bytes(head[8:12], "big"), bytes(head[12:44])
    # 2. Common header
    if len(head) < 8:
        raise Invalid("malformed_header", detail=f"the object ends at byte {len(head)}")
    if head[6] != 0x01:
        raise Invalid("unsupported_alg", detail=f"alg {head[6]}")
    if head[7] != 0x00:
        raise Invalid("unsupported_flags", detail=f"flags 0x{head[7]:02x}")
    if len(head) < HEADER_LEN:
        raise Invalid("malformed_header", detail=f"the header ends at byte {len(head)}")
    fpm = v.frame_pt_max
    if not FRAME_PT_MAX_MIN <= fpm <= FRAME_PT_MAX_MAX:
        raise Invalid("malformed_header", detail=f"frame_pt_max {fpm}")
    # 3. Key block
    if int.from_bytes(head[44:46], "big") != ENC_LEN or int.from_bytes(head[111:113], "big") != WRAP_LEN:
        raise Invalid("malformed_header", detail="enc_len or wrap_len")
    enc = bytes(head[46:111])
    try:
        decode_enc(enc)
    except ValueError as e:
        raise Invalid("malformed_header", detail=str(e)) from None
    # 4. Key selection by kid, with no other key tried (Section 10.4), and the open.
    sk_r = keyring.get(v.kid)
    if sk_r is None:
        raise Invalid("unknown_key")
    info = INFO_LABEL + hashlib.sha256(head[:INFO_END]).digest()
    try:
        data_key = hpke_open(enc, sk_r, info, bytes(head[INFO_END:HEADER_LEN]))
    except InvalidTag:
        raise Invalid("header_auth_failed") from None
    aead = AESGCM(data_key)
    # 5. Frames
    chain, payload_sha, last_byte = Chain(), hashlib.sha256(), b""
    first = bytearray() if keep_first_record else None
    index = 0
    while True:
        frame_header = src.read(FRAME_HEADER_LEN)
        if not frame_header:
            v.structure, v.incomplete_reason = "incomplete", "missing_final"
            break
        if len(frame_header) < FRAME_HEADER_LEN:
            v.structure, v.incomplete_reason = "incomplete", "partial_frame"
            break
        frame_type, ct_len = frame_header[0], int.from_bytes(frame_header[1:5], "big")
        # Bounds before reading, so no frame allocates more than frame_pt_max + 16.
        if frame_type == DATA:
            if not TAG_LEN + 1 <= ct_len <= fpm + TAG_LEN:
                raise Invalid("malformed_frame", index, f"DATA ct_len {ct_len}")
            # The frame-count bound (Section 7.2), checked before decrypting.
            pt_so_far = v.pt_len + ct_len - TAG_LEN
            if index + 1 > -(-pt_so_far // MIN_AVG) + FLUSH_ALLOWANCE:
                raise Invalid("malformed_frame", index, "beyond the frame-count bound")
        elif frame_type == FINAL:
            if ct_len != FINAL_CT_LEN:
                raise Invalid("malformed_frame", index, f"FINAL ct_len {ct_len}")
        else:
            raise Invalid("malformed_frame", index, f"type 0x{frame_type:02x}")
        ct = src.read(ct_len)
        if len(ct) < ct_len:
            v.structure, v.incomplete_reason = "incomplete", "partial_frame"
            break
        try:
            pt = aead.decrypt(frame_nonce(index, frame_type), ct, frame_aad(index, frame_type))
        except InvalidTag:
            raise Invalid("frame_auth_failed", index) from None
        if frame_type == DATA:
            v.pt_len += len(pt)
            chain.update(pt)
            payload_sha.update(pt)
            last_byte = pt[-1:]
            if first is not None and v.first_record is None:
                end = pt.find(b"\n")
                first += pt if end < 0 else pt[: end + 1]
                if end >= 0:
                    v.first_record = bytes(first)
            if emit is not None:
                emit(pt)
            index += 1
            v.data_frames = index
            continue
        # The FINAL frame, at index `index`.
        if src.read(1):
            raise Invalid("trailing_data", index)
        status, pt_len = pt[0], int.from_bytes(pt[1:9], "big")
        chain_count, chain_head = int.from_bytes(pt[9:17], "big"), pt[17:49]
        if status not in (COMPLETE, TRUNCATED):
            raise Invalid("malformed_trailer", detail=f"status 0x{status:02x}")
        if pt_len != v.pt_len:
            raise Invalid("trailer_mismatch", detail=f"pt_len {pt_len}, payload {v.pt_len} bytes")
        if status == COMPLETE and v.pt_len > 0 and last_byte != b"\n":
            raise Invalid("trailer_mismatch", detail="COMPLETE, but the payload does not end with LF")
        if (chain.count, chain.head) != (chain_count, chain_head):
            raise Invalid("chain_mismatch")
        v.structure = "complete" if status == COMPLETE else "truncated"
        break
    v.chain_count, v.chain_head, v.payload_sha256 = chain.count, chain.head, payload_sha.digest()


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_anchor(path, record: dict | None):
    """Step 0, over the exact bytes, before anything is decrypted. Returns
    (authenticity, mismatch_field, (sha256, length) of the bytes or None)."""
    if record is None:
        return "unanchored", "", None
    digest = record.get("contentDigest")
    if not digest:
        return "no_anchor", "", None
    container = record.get("containerFormat")
    if container is not None and container != "slrec2":
        return "mismatch", "container_format", None
    size = record.get("sizeBytes")
    if not _is_int(size):
        return "mismatch", "byte_len", None
    with _open_object(path) as f:
        src = _Counted(f, min(size, MAX_OBJECT_LEN))
        try:
            while src.read(1 << 20):
                pass
        except _LimitExceeded:  # more bytes than the record says (Section 10.7)
            return "mismatch", "byte_len", None
    if src.count != size:
        return "mismatch", "byte_len", None
    if "sha256:" + src.sha.hexdigest() != digest:
        return "mismatch", "content_digest", None
    return "anchored", "", (src.sha.digest(), src.count)


def _no_duplicate_names(pairs):
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError("duplicate member name")
    return dict(pairs)


def _reject_constant(name):
    raise ValueError(f"{name} is not JSON")


def _strict_json(text: str):
    return json.loads(text, object_pairs_hook=_no_duplicate_names, parse_constant=_reject_constant)


def payload_recording_id(first_record: bytes) -> str | None:
    """Step 6: the header record's sessionlayer.recording_id; None when it is missing,
    the record is not one UTF-8 JSON text without a BOM, or any object in it repeats a
    member name (R1, R3). Raises _LimitExceeded when the record nests deeper than the
    JSON parser goes: a local limit (Section 10.8), not evidence about the object."""
    try:
        rid = _strict_json(first_record.decode("utf-8"))["sessionlayer"]["recording_id"]
    except RecursionError:
        raise _LimitExceeded from None
    except (ValueError, KeyError, TypeError):
        return None
    return rid if isinstance(rid, str) else None


def check_record(v: Verdict, record: dict) -> str:
    """Step 6, for an ANCHORED object: returns the mismatching field, or ""."""
    status = record.get("status")
    if (
        status not in ("finalized", "truncated", "failed")
        or (status == "finalized" and v.structure != "complete")
        or (status == "truncated" and v.structure != "truncated")
    ):
        return "status"
    head = record.get("hashChainHead")
    if head and head != "sha256:" + v.chain_head.hex():
        return "hash_chain_head"
    kid = record.get("kid")
    if kid and kid != v.kid.hex():
        return "kid"
    if v.first_record is not None:
        rid = payload_recording_id(v.first_record)
        if rid is None or rid != record.get("id"):
            return "recording_id"
    return ""


class ObjectChanged(Exception):
    pass


def read_recording(path, keyring: dict, record: dict | None = None) -> Verdict:
    """Section 10.3 over the object (a Snapshot, or a path): both verdicts, no plaintext
    released."""
    v = Verdict()
    v.authenticity, v.mismatch_field, anchored_bytes = check_anchor(path, record)
    with _open_object(path) as f:
        v.file_size = path.size if isinstance(path, Snapshot) else os.fstat(f.fileno()).st_size
        src = _Counted(f, MAX_OBJECT_LEN)
        try:
            _scan(src, keyring, v, keep_first_record=v.authenticity == "anchored")
        except Invalid as e:
            v.structure, v.error, v.error_index, v.detail = "invalid", e.code, e.index, e.detail
        except _LimitExceeded:
            v.structure, v.error = "invalid", "limit_exceeded"
            v.detail = f"more than {MAX_OBJECT_LEN} bytes"
    v.object_sha256, v.object_len = src.sha.digest(), src.count
    if v.authenticity == "anchored" and v.structure in ("complete", "truncated"):
        if (v.object_sha256, v.object_len) != anchored_bytes:
            raise ObjectChanged
        v.record_status = record.get("status")
        try:
            field = check_record(v, record)
        except _LimitExceeded:
            v.structure, v.error = "invalid", "limit_exceeded"
            v.detail = "the header record nests deeper than this reader's JSON parser goes"
            return v
        if field:
            v.authenticity, v.mismatch_field = "mismatch", field
    return v


def write_payload(path, keyring: dict, v: Verdict, emit) -> None:
    """Decrypts the object again, passing the payload to `emit`, and fails if the bytes
    are not the ones `read_recording` verified."""
    again = Verdict()
    try:
        with _open_object(path) as f:
            src = _Counted(f, MAX_OBJECT_LEN)
            _scan(src, keyring, again, emit=emit)
    except (Invalid, _LimitExceeded):
        raise ObjectChanged from None
    if (again.structure, src.sha.digest(), src.count) != (v.structure, v.object_sha256, v.object_len):
        raise ObjectChanged


# --------------------------------------------------------------------------------------
# Presentation (Sections 10.5, 10.6, 15.6) and the command line


def exit_status(v: Verdict, allow_unanchored: bool = False, forensic: bool = False) -> int:
    if v.authenticity == "mismatch":
        return 5
    if v.structure == "invalid":
        if v.error.startswith("unsupported_"):
            return 6
        return 7 if v.error == "unknown_key" else 1
    if v.structure == "incomplete":
        return EXIT_FORENSIC if forensic else 4
    anchored = v.authenticity == "anchored"
    if v.structure == "truncated":
        return 3 if anchored else 8
    return 0 if anchored or allow_unanchored else 2


_MEANING = {
    "unsupported_alg": "written by a newer format revision; this tool needs an upgrade. "
    "This is not a sign of tampering",
    "unsupported_flags": "written by a newer format revision; this tool needs an upgrade. "
    "This is not a sign of tampering",
    "malformed_header": "the header is corrupt, or a broken writer produced it",
    "header_auth_failed": "a header byte, the ephemeral key or the wrapped data key was altered",
    "malformed_frame": "corruption, tampering or a broken writer",
    "frame_auth_failed": "a frame was altered, moved, removed or taken from another object",
    "trailing_data": "bytes follow the FINAL frame: an appended frame or concatenated objects",
    "malformed_trailer": "a broken writer, or a forgery by a key holder",
    "trailer_mismatch": "a broken writer, or a forgery by a key holder",
    "chain_mismatch": "a broken writer, or a forgery by a key holder",
    "limit_exceeded": "a limit of this reader, not a sign of tampering",
}


def _structure_line(v: Verdict) -> str:
    frames = f"{v.data_frames} data frame{'' if v.data_frames == 1 else 's'}"
    if v.structure in ("complete", "truncated"):
        return (
            f"{v.structure.upper()}: {frames}, {v.pt_len} payload bytes, {v.chain_count} records, "
            f"chain head sha256:{v.chain_head.hex()}"
        )
    if v.structure == "incomplete":
        return f"INCOMPLETE ({v.incomplete_reason}): {frames} decrypted, {v.pt_len} payload bytes"
    where = f" at frame {v.error_index}" if v.error_index is not None else ""
    detail = f": {v.detail}" if v.detail and v.error != "unsupported_format" else ""
    return f"INVALID ({v.error}{where}){detail}"


def _authenticity_line(v: Verdict) -> str:
    if v.authenticity == "anchored":
        return "ANCHORED: the object matches the record's sizeBytes and contentDigest"
    if v.authenticity == "unanchored":
        return "UNANCHORED: no Control Plane record was given"
    if v.authenticity == "no_anchor":
        return "NO_ANCHOR: the record has no contentDigest"
    return f"MISMATCH ({v.mismatch_field}): the object is not the one the record describes"


def _result_line(v: Verdict, source: str, allow_unanchored: bool, forensic: bool = False) -> str:
    if v.authenticity == "mismatch":
        return (
            f"MISMATCH ({v.mismatch_field}): the object does not match the {source}. "
            "It is not the recording; nothing was written"
        )
    if v.structure == "invalid":
        if v.error == "unsupported_format":
            if v.detail == "SLREC1":
                return (
                    "INVALID (unsupported_format): this is an SLREC1 object, the pre-1.0 recording "
                    "format, which SessionLayer 1.0 does not read. Use the decrypt tool of the 0.0.x "
                    "release that wrote it"
                )
            return "INVALID (unsupported_format): not an SLREC2 object; a future format, or not a recording"
        if v.error == "unknown_key":
            return (
                f"INVALID (unknown_key): no key given has kid {v.kid.hex()}. The recording is sealed "
                "to another customer recording key; compare the kid with the key's fingerprintSha256"
            )
        where = f" at frame {v.error_index}" if v.error_index is not None else ""
        return f"INVALID ({v.error}{where}): {_MEANING[v.error]}. Nothing was written"
    if v.structure == "incomplete":
        unauth = "" if v.authenticity == "anchored" else " and NOT AUTHENTICATED"
        if forensic:
            frames = f"{v.data_frames} data frame{'' if v.data_frames == 1 else 's'}"
            return (
                f"INCOMPLETE ({v.incomplete_reason}): the object ends without its FINAL frame. It is not "
                f"a complete recording{unauth}. --forensic writes the prefix the {frames} that decrypted "
                f"and verified hold, up to its last complete record; exit status {EXIT_FORENSIC}"
            )
        return (
            f"INCOMPLETE ({v.incomplete_reason}): the object ends without its FINAL frame. It is not "
            f"a complete recording{unauth}; nothing was written"
        )
    if v.authenticity == "anchored":
        line = f"{v.structure.upper()} and AUTHENTICATED against the {source}"
        if v.structure == "truncated":
            line += ": capture stopped before the session ended, so the recording covers only its start"
        return line
    reason = (
        "no Control Plane record was given" if v.authenticity == "unanchored" else "the record has no contentDigest"
    )
    if v.structure == "complete" and allow_unanchored:
        return f"COMPLETE, NOT AUTHENTICATED: {reason}; exit status 0 because of --allow-unanchored"
    line = (
        f"{v.structure.upper()}, structurally valid, NOT AUTHENTICATED: {reason}. Anyone holding the "
        "customer public key can produce such an object"
    )
    if v.structure == "truncated":
        line += ". Capture stopped before the session ended"
    return line


def report(v: Verdict, path: str, record_path: str | None, allow_unanchored: bool, forensic: bool = False) -> None:
    source = "operator-supplied Control Plane record"
    out = [f"object:       {path}, {v.file_size} bytes"]
    if v.kid is not None:
        out[0] += f", kid {v.kid.hex()}, frame_pt_max {v.frame_pt_max}"
    if record_path is None:
        out.append("record:       none given (--record), so the object cannot be authenticated")
    else:
        out.append(f"record:       {record_path}, operator-supplied, checked under {ANCHOR_PROFILE}")
    out.append(f"structure:    {_structure_line(v)}")
    out.append(f"authenticity: {_authenticity_line(v)}")
    out.append(f"result:       {_result_line(v, source, allow_unanchored, forensic)}")
    if v.authenticity == "anchored" and v.record_status == "failed":
        out.append(
            "note:         the Control Plane recorded this upload as failed; the object is the one the Gateway reported"
        )
    print("\n".join(out), file=sys.stderr)


def report_json(v: Verdict, allow_unanchored: bool, forensic: bool = False) -> dict:
    """The verdicts, with the member names of the Section 16.2 `expected` object."""
    r = {"structure": v.structure, "authenticity": v.authenticity, "authenticated": v.authenticity == "anchored"}
    if v.structure == "incomplete":
        r["incomplete_reason"] = v.incomplete_reason
    if v.structure == "invalid":
        r["error"] = v.error
        if v.error_index is not None:
            r["error_frame_index"] = v.error_index
    else:
        r.update(
            data_frames=v.data_frames,
            pt_len=v.pt_len,
            chain_count=v.chain_count,
            chain_head_hex=v.chain_head.hex(),
            payload_sha256_hex=v.payload_sha256.hex(),
        )
    if v.authenticity == "mismatch":
        r["mismatch_field"] = v.mismatch_field
    if v.kid is not None:
        r["kid_hex"] = v.kid.hex()
    r["anchor_profile"] = ANCHOR_PROFILE
    r["exit_status"] = exit_status(v, allow_unanchored, forensic)
    if forensic and v.forensic_prefix:
        r["forensic"] = True
    return r


# Escape sequences are removed for readability; then no control character except tab
# and newline is left, so recorded output cannot act on the viewer's terminal (15.6).
_ESCAPE_SEQUENCES = re.compile(
    r"\x1b[P\]X^_][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC, DCS, SOS, PM and APC strings
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b[ -/]*[0-~]"  # any other escape sequence
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def neutralise(text: str) -> str:
    text = _ESCAPE_SEQUENCES.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROLS.sub("\ufffd", text)


class TextRenderer:
    """Writes the terminal output ("o" events) of the payload as plain text. The first
    record is the header; unknown event codes are ignored (R7); a record that is not an
    event is reported and skipped (R8); a trailing partial record is ignored (R5)."""

    def __init__(self, out):
        self.out, self.pending, self.records, self.bad, self.first_bad = out, bytearray(), 0, 0, 0

    def feed(self, data: bytes) -> None:
        self.pending += data
        start = 0
        while True:
            end = self.pending.find(b"\n", start)
            if end < 0:
                break
            self.records += 1
            if not self._render(bytes(self.pending[start:end])):
                self.bad += 1
                self.first_bad = self.first_bad or self.records
            start = end + 1
        del self.pending[:start]

    def _render(self, line: bytes) -> bool:
        try:
            record = _strict_json(line.decode("utf-8"))
        except (ValueError, RecursionError):
            return False
        if self.records == 1:
            return isinstance(record, dict)
        if not (isinstance(record, list) and len(record) == 3 and isinstance(record[1], str)):
            return False
        time, code, data = record
        if not (isinstance(time, (int, float)) and not isinstance(time, bool) and isinstance(data, str)):
            return False
        if code == "o":
            self.out.write(neutralise(data))
        return True

    def close(self) -> None:
        self.out.flush()
        if self.bad:
            print(
                f"payload:      {self.bad} record(s) are not valid asciicast records, the first is "
                f"record {self.first_bad}; the payload does not conform (skipped)",
                file=sys.stderr,
            )


class WholeRecords:
    """Passes the payload on up to its last LF. The rest, a partial record at the end of
    an INCOMPLETE prefix, is withheld and never written (Section 10.5)."""

    def __init__(self, emit):
        self.emit, self.held, self.written = emit, bytearray(), 0

    def feed(self, data: bytes) -> None:
        self.held += data
        end = self.held.rfind(b"\n")
        if end >= 0:
            self.emit(bytes(self.held[: end + 1]))
            self.written += end + 1
            del self.held[: end + 1]


def _read_file(path: str, what: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise UsageError(f"cannot read the {what} {path}: {e.strerror}") from None


class Snapshot:
    """The object, read from its path once, into a private temporary file with no name
    (ciphertext only, in TMPDIR). Every pass reads this copy: the bytes checked are the
    bytes written, so a file replaced or rewritten at the path while the tool runs cannot
    reach the output, and every check is done before the first byte is written."""

    def __init__(self, path: str):
        self.path = path
        try:
            self.file = tempfile.TemporaryFile(prefix="decrypt_slrec-")
        except OSError as e:
            raise UsageError(f"cannot make a private copy of the object in TMPDIR: {e.strerror}") from None
        try:
            src = open(path, "rb")
        except OSError as e:
            self.file.close()
            raise UsageError(f"cannot read the object {path}: {e.strerror}") from None
        # One byte past the reader's limit is enough for every pass to see it exceeded.
        remaining = MAX_OBJECT_LEN + 1
        with src:
            self.size = os.fstat(src.fileno()).st_size
            while remaining:
                try:
                    chunk = src.read(min(1 << 20, remaining))
                except OSError as e:
                    self.file.close()
                    raise UsageError(f"cannot read the object {path}: {e.strerror}") from None
                if not chunk:
                    break
                try:
                    self.file.write(chunk)
                except OSError as e:
                    self.file.close()
                    raise UsageError(f"cannot copy the object into TMPDIR: {e.strerror}") from None
                remaining -= len(chunk)
        self.file.flush()

    def close(self) -> None:
        self.file.close()


def _open_object(source):
    """A reader over the object from its start: the Snapshot's copy, or a path (as the
    tests use it)."""
    if isinstance(source, Snapshot):
        source.file.seek(0)
        return contextlib.nullcontext(source.file)
    try:
        return open(source, "rb")
    except OSError as e:
        raise UsageError(f"cannot read the object {source}: {e.strerror}") from None


def load_record(path: str) -> dict:
    """A RecordingResource (GET /v1/recordings/{recordingId}) or an export's record file."""
    try:
        record = _strict_json(_read_file(path, "record").decode("utf-8"))
    except (ValueError, RecursionError) as e:
        raise UsageError(f"{path}: not a JSON record ({e})") from None
    if not isinstance(record, dict):
        raise UsageError(f"{path}: the record is not a JSON object")
    if "items" in record and "id" not in record:
        raise UsageError(f"{path}: this is a list; give one recording (GET /v1/recordings/{{recordingId}})")
    if record.get("schema", RECORD_SCHEMA) != RECORD_SCHEMA:
        raise UsageError(f"{path}: unknown record schema {record.get('schema')!r}")
    return record


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def main(argv=None) -> int:
    doc = __doc__.split("\n\n")
    parser = _Parser(
        prog="decrypt_slrec.py",
        description="\n\n".join(doc[:3]),
        epilog="\n\n".join(doc[3:]),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("object", help="the recording object (SLREC2)")
    parser.add_argument(
        "--key",
        action="append",
        metavar="FILE",
        help="a customer recording PRIVATE key, PEM or DER; repeat it to give several, and the "
        f"object's kid selects one (default: {DEFAULT_KEY}, the quickstart demo key)",
    )
    parser.add_argument(
        "--record",
        metavar="FILE",
        help="the Control Plane record of the recording, JSON: the response of "
        "GET /v1/recordings/{recordingId}, or an export's .record.json",
    )
    parser.add_argument(
        "--allow-unanchored",
        action="store_true",
        help="exit 0 for a COMPLETE object that cannot be authenticated (no record, or a record "
        "without contentDigest); it still prints COMPLETE, NOT AUTHENTICATED",
    )
    parser.add_argument(
        "--text",
        action="store_true",
        help="write only the recorded terminal output, as plain text with control sequences removed",
    )
    parser.add_argument(
        "--forensic",
        action="store_true",
        help="for an INCOMPLETE object, write the prefix its verified DATA frames hold, up to the last "
        f"complete record, labelled INCOMPLETE; exit status {EXIT_FORENSIC}. Every other outcome is unchanged",
    )
    parser.add_argument("--report", metavar="FILE", help="also write the verdicts to FILE as JSON")
    args = parser.parse_args(argv)

    snapshot = None
    try:
        keyring = {}
        for key_path in args.key or [DEFAULT_KEY]:
            key = load_key(key_path)
            keyring[kid_of(key.public_key())] = key
        record = load_record(args.record) if args.record else None
        snapshot = Snapshot(args.object)
        v = read_recording(snapshot, keyring, record)
        forensic = args.forensic and v.forensic_prefix
        report(v, args.object, args.record, args.allow_unanchored, forensic)
        if v.presentable or forensic:
            if args.text:
                renderer = TextRenderer(sys.stdout)
                write_payload(snapshot, keyring, v, renderer.feed)
                renderer.close()
            elif sys.stdout.isatty():
                print(
                    "payload:      not written to a terminal; redirect standard output to a file, or use --text",
                    file=sys.stderr,
                )
            elif forensic:
                whole = WholeRecords(sys.stdout.buffer.write)
                write_payload(snapshot, keyring, v, whole.feed)
                sys.stdout.buffer.flush()
                print(
                    f"forensic:     wrote {whole.written} of the {v.pt_len} verified payload bytes; the "
                    f"{len(whole.held)} after the last complete record were withheld",
                    file=sys.stderr,
                )
            else:
                write_payload(snapshot, keyring, v, sys.stdout.buffer.write)
                sys.stdout.buffer.flush()
        if args.report:
            try:
                with open(args.report, "w", encoding="utf-8") as f:
                    json.dump(report_json(v, args.allow_unanchored, forensic), f, indent=2)
                    f.write("\n")
            except OSError as e:
                raise UsageError(f"cannot write the report {args.report}: {e.strerror}") from None
    except UsageError as e:
        print(f"decrypt_slrec.py: error: {e}", file=sys.stderr)
        return EXIT_USAGE
    except ObjectChanged:
        print(
            f"decrypt_slrec.py: error: {args.object} changed while it was being read; discard any output",
            file=sys.stderr,
        )
        return EXIT_USAGE
    finally:
        if snapshot is not None:
            snapshot.close()
    return exit_status(v, args.allow_unanchored, forensic)


if __name__ == "__main__":
    sys.exit(main())
