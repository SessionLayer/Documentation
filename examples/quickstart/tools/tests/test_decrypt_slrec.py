#!/usr/bin/env python3
"""Runs the SLREC2 test vectors through decrypt_slrec.py and checks its verdicts, its
exit statuses and what it writes.

    python3 tests/test_decrypt_slrec.py [--tool PATH] [--vectors MANIFEST]...

Every run builds the cases of `contracts/recording/slrec-v2.md` Section 16.5 with
slrec2_vectors.py, as a manifest in the Section 16.2 format, and runs each object
vector through the command line three times: as given, with --allow-unanchored, and
with --forensic, whose output for an INCOMPLETE object is checked against a prefix
decrypted here with slrec2_vectors' primitives rather than the tool's. It also
checks the tool's HPKE against the RFC 9180 test vectors (Section 6.5), the `kid` of
every manifest key (Section 16.3), and the limits of Section 10.7 with a faked length.

--vectors runs another manifest in the same format the same way. That is the hook for
the generated vectors Contracts publishes at contracts/recording/vectors/ (Section
16.1): pass their slrec2-vectors.json, and the objects/ directory next to it is used.
A vector without an object carries a `kind`: `hpke`, `nonce-table` and `kid` are
checked against the tool; `writer-only` and `hedge-tag1` are writer obligations, listed
as notes; any other kind fails, so a new kind is never skipped silently.

--tool names the decrypt_slrec.py under test; the default is the one next to tests/.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import importlib.util
import io
import json
import os
import pty
import struct
import subprocess
import sys
import tempfile
import traceback

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slrec2_vectors  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
VERDICT_KEYS = ("structure", "authenticity", "authenticated", "incomplete_reason", "error", "mismatch_field")
DETAIL_KEYS = ("error_frame_index", "data_frames", "pt_len", "chain_count", "chain_head_hex", "payload_sha256_hex")


def expected_exit(e: dict, allow_unanchored: bool) -> int:
    """The exit statuses of Section 10.6, first matching row wins."""
    if e["authenticity"] == "mismatch":
        return 5
    if e["structure"] == "invalid":
        if e["error"].startswith("unsupported_"):
            return 6
        return 7 if e["error"] == "unknown_key" else 1
    if e["structure"] == "incomplete":
        return 4
    if e["structure"] == "truncated":
        return 3 if e["authenticity"] == "anchored" else 8
    return 0 if e["authenticity"] == "anchored" or allow_unanchored else 2


class Checks:
    def __init__(self):
        self.failed, self.passed, self.notes = [], 0, []

    def result(self, name: str, problems: list) -> None:
        if problems:
            self.failed.append(name)
            print(f"FAIL {name}: " + "; ".join(problems), flush=True)
        else:
            self.passed += 1
            print(f"PASS {name}", flush=True)


def load_tool(path: str):
    spec = importlib.util.spec_from_file_location("decrypt_slrec", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_pem(key, path: str) -> None:
    with open(path, "wb") as f:
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )


def run_tool(tool: str, args: list, stdout=subprocess.PIPE):
    return subprocess.run([sys.executable, tool, *args], stdout=stdout, stderr=subprocess.PIPE, timeout=600)


def reference_prefix(obj: bytes, keys: list) -> bytes:
    """The plaintext of an object's whole DATA frames, in order, decrypted with
    slrec2_vectors' primitives rather than the tool's: for an INCOMPLETE object, the
    prefix --forensic may write before it drops a trailing partial record."""
    ref = slrec2_vectors
    sk_r = next(k for k in keys if ref.kid_of(k.public_key()) == obj[12:44])
    enc = obj[46:111]
    pk_e = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), enc)
    info = ref.INFO_LABEL + hashlib.sha256(obj[: ref.INFO_END]).digest()
    key, base_nonce = ref.hpke_key_schedule(sk_r.exchange(ec.ECDH(), pk_e), enc, ref.point(sk_r.public_key()), info)
    aead = AESGCM(AESGCM(key).decrypt(base_nonce, obj[ref.INFO_END : ref.HEADER_LEN], b""))
    out, pos, index = bytearray(), ref.HEADER_LEN, 0
    while pos + 5 <= len(obj) and obj[pos] == ref.DATA:
        n = struct.unpack_from(">I", obj, pos + 1)[0]
        if pos + 5 + n > len(obj):
            break
        out += aead.decrypt(ref.nonce(index, ref.DATA), obj[pos + 5 : pos + 5 + n], ref.aad(index, ref.DATA))
        pos, index = pos + 5 + n, index + 1
    return bytes(out)


def check_forensic(tool: str, work: str, args: list, obj_path: str, obj: bytes, key_files: dict, vec: dict) -> list:
    """--forensic (Section 10.5): an INCOMPLETE object's verified prefix, up to its last
    complete record, labelled, with exit status 9; every other outcome as without it."""
    problems, e = [], vec["expected"]
    report_path = os.path.join(work, "forensic.json")
    run = run_tool(tool, args + ["--forensic", "--report", report_path, obj_path])
    stderr = run.stderr.decode("utf-8", "replace")
    if e["structure"] != "incomplete" or e["authenticity"] == "mismatch":
        want = expected_exit(e, False)
        if run.returncode != want:
            problems.append(f"exit {run.returncode} with --forensic, want {want}")
        presentable = e["structure"] in ("complete", "truncated") and e["authenticity"] != "mismatch"
        if presentable:
            want_sha = e.get("payload_sha256_hex")
            if want_sha and hashlib.sha256(run.stdout).hexdigest() != want_sha:
                problems.append("--forensic changed the payload of a presentable object")
        elif run.stdout:
            problems.append(f"--forensic wrote {len(run.stdout)} bytes for an outcome it must not present")
        return problems
    keys = []
    for name in vec["reader_keys"]:
        if name in key_files:
            with open(key_files[name], "rb") as f:
                keys.append(serialization.load_pem_private_key(f.read(), None))
    prefix = reference_prefix(obj, keys)
    if "payload_sha256_hex" in e and hashlib.sha256(prefix).hexdigest() != e["payload_sha256_hex"]:
        return ["the reference prefix is not the vector's payload: the test is wrong"]
    want_out = prefix[: prefix.rfind(b"\n") + 1]
    if run.returncode != 9:
        problems.append(f"exit {run.returncode} with --forensic, want 9: {stderr.strip()[-300:]}")
    if run.stdout != want_out:
        problems.append(
            f"--forensic wrote {len(run.stdout)} bytes, want the {len(want_out)} of the "
            f"{len(prefix)}-byte verified prefix up to its last complete record"
        )
    if "INCOMPLETE" not in stderr or "--forensic" not in stderr:
        problems.append("the forensic output is not labelled INCOMPLETE")
    if not e["authenticated"] and "NOT AUTHENTICATED" not in stderr:
        problems.append("the forensic output is not labelled NOT AUTHENTICATED")
    if os.path.exists(report_path):
        with open(report_path) as f:
            got = json.load(f)
        if got.get("exit_status") != 9 or got.get("forensic") is not True:
            problems.append(f"the report says exit {got.get('exit_status')}, forensic {got.get('forensic')}")
    else:
        problems.append("no report written with --forensic")
    return problems


def check_object_vector(tool: str, work: str, manifest_dir: str, key_files: dict, vec: dict) -> list:
    problems = []
    if "object_b64" in vec:
        obj = base64.b64decode(vec["object_b64"])
    else:
        with open(os.path.join(manifest_dir, vec["object_file"]), "rb") as f:
            obj = f.read()
    if hashlib.sha256(obj).hexdigest() != vec["object_sha256_hex"]:
        return ["the object does not match object_sha256_hex"]
    obj_path = os.path.join(work, "object.slrec")
    with open(obj_path, "wb") as f:
        f.write(obj)
    args = [a for name in vec["reader_keys"] for a in ("--key", key_files[name])]
    if vec.get("cp_record") is not None:
        rec_path = os.path.join(work, "object.slrec.record.json")
        with open(rec_path, "w") as f:
            json.dump(vec["cp_record"], f)
        args += ["--record", rec_path]
    e = vec["expected"]
    presentable = e["structure"] in ("complete", "truncated") and e["authenticity"] != "mismatch"
    for allow in (False, True):
        report_path = os.path.join(work, "report.json")
        run = run_tool(tool, args + ["--report", report_path] + (["--allow-unanchored"] if allow else []) + [obj_path])
        label = " (--allow-unanchored)" if allow else ""
        stderr = run.stderr.decode("utf-8", "replace")
        want = expected_exit(e, allow)
        if run.returncode != want:
            problems.append(f"exit {run.returncode}, want {want}{label}: {stderr.strip()[-300:]}")
            continue
        with open(report_path) as f:
            got = json.load(f)
        for k in VERDICT_KEYS:
            if got.get(k) != e.get(k):
                problems.append(f"{k} {got.get(k)!r}, want {e.get(k)!r}{label}")
        for k in DETAIL_KEYS:
            if k in e and got.get(k) != e[k]:
                problems.append(f"{k} {got.get(k)!r}, want {e[k]!r}{label}")
        if got.get("exit_status") != run.returncode:
            problems.append(f"the report says exit {got.get('exit_status')}{label}")
        for line in ("structure:", "authenticity:", "result:"):
            if line not in stderr:
                problems.append(f"no '{line}' line on stderr{label}")
        if presentable:
            want_sha = e.get("payload_sha256_hex", got.get("payload_sha256_hex"))
            if hashlib.sha256(run.stdout).hexdigest() != want_sha:
                problems.append(f"stdout is not the payload{label}")
            if not e["authenticated"] and "NOT AUTHENTICATED" not in stderr:
                problems.append(f"an unauthenticated payload is not labelled NOT AUTHENTICATED{label}")
        elif run.stdout:
            problems.append(f"{len(run.stdout)} bytes on stdout for an outcome that must not be presented{label}")
        if allow and want != expected_exit(e, False) and "COMPLETE, NOT AUTHENTICATED" not in stderr:
            problems.append("--allow-unanchored changed the exit status without printing COMPLETE, NOT AUTHENTICATED")
        if e["structure"] == "truncated" and e["authenticated"] and "capture stopped" not in stderr:
            problems.append("TRUNCATED is not shown as capture that stopped early")
        if vec["name"] == "magic-slrec1" and "pre-1.0" not in stderr:
            problems.append("SLREC1 is not named as the pre-1.0 format")
    problems += check_forensic(tool, work, args, obj_path, obj, key_files, vec)
    return problems


def check_derivation(checks: Checks, tool, keys: dict, private: dict, vec: dict, name: str) -> list:
    """A vector without an object (slrec-v2.md Section 16.2): `kind` names the check."""
    data, problems = vec["data"], []
    if vec["kind"] == "hpke":
        enc, ct, info = (bytes.fromhex(data[k]) for k in ("enc_hex", "ct_hex", "info_hex"))
        sk = private[data["key"]]
        shared, key, base_nonce = tool.hpke_context(enc, sk, info)
        for field, value in (("shared_secret_hex", shared), ("key_hex", key), ("base_nonce_hex", base_nonce)):
            if field in data and value.hex() != data[field]:
                problems.append(field)
        if tool.hpke_open(enc, sk, info, ct).hex() != data["pt_hex"]:
            problems.append("the tool's HPKE does not open it")
        try:
            from cryptography.hazmat.primitives import hpke
        except ImportError:
            checks.notes.append(f"{name}: cryptography {_pyca_version()} has no HPKE; library cross-check not run")
        else:
            suite = hpke.Suite(hpke.KEM.P256, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)
            if suite.decrypt(enc + ct, sk, info).hex() != data["pt_hex"]:
                problems.append("cryptography's HPKE does not open it")
    elif vec["kind"] == "nonce-table":
        for row in data:
            if (
                tool.frame_nonce(row["index"], row["type"]).hex() != row["nonce_hex"]
                or tool.frame_aad(row["index"], row["type"]).hex() != row["aad_hex"]
            ):
                problems.append(f"index {row['index']} type {row['type']}")
    elif vec["kind"] == "kid":
        public = serialization.load_der_public_key(bytes.fromhex(keys[data["key"]]["public_spki_der_hex"]))
        if tool.kid_of(public).hex() != data["kid_hex"]:
            problems.append(f"kid {tool.kid_of(public).hex()}, want {data['kid_hex']}")
    else:
        problems.append(f"unknown kind {vec['kind']!r}; extend this runner")
    return problems


def check_manifest(checks: Checks, tool_path: str, tool, manifest_path: str, prefix: str) -> None:
    with open(manifest_path) as f:
        manifest = json.load(f)
    manifest_dir = os.path.dirname(os.path.abspath(manifest_path))
    keys_dir = tempfile.mkdtemp(prefix="slrec2-keys-")
    key_files, private = {}, {}
    for name, entry in manifest["keys"].items():
        problems = []
        if "private_pkcs8_der_hex" in entry:
            key = serialization.load_der_private_key(bytes.fromhex(entry["private_pkcs8_der_hex"]), None)
            private[name] = key
            key_files[name] = os.path.join(keys_dir, f"{name}.pem")
            write_pem(key, key_files[name])
            public = key.public_key()
        else:
            try:
                public = serialization.load_der_public_key(bytes.fromhex(entry["public_spki_der_hex"]))
            except ValueError:
                # The tool takes only private keys, so it never decodes this encoding itself.
                checks.notes.append(
                    f"{prefix}key {name}: the DER parser rejects this encoding; the tool reads only private keys"
                )
                continue
        if tool.kid_of(public).hex() != entry["kid_hex"]:
            problems.append(f"kid {tool.kid_of(public).hex()}, want {entry['kid_hex']}")
        checks.result(f"{prefix}key {name}: kid", problems)

    object_vectors = [v for v in manifest["vectors"] if "kind" not in v]
    for vec in manifest["vectors"]:
        if "kind" not in vec:
            continue
        name = f"{prefix}{vec['name']}"
        if vec["kind"] in ("writer-only", "hedge-tag1"):
            checks.notes.append(f"{name}: a writer obligation ({vec['kind']}); nothing for a reader to check")
            continue
        try:
            problems = check_derivation(checks, tool, manifest["keys"], private, vec, name)
        except Exception:
            problems = [traceback.format_exc()]
        checks.result(name, problems)

    def one(vec):
        with tempfile.TemporaryDirectory(prefix="slrec2-") as work:
            try:
                return vec["name"], check_object_vector(tool_path, work, manifest_dir, key_files, vec)
            except Exception:
                return vec["name"], [traceback.format_exc()]

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        for name, problems in pool.map(one, object_vectors):
            checks.result(f"{prefix}{name}", problems)


def _pyca_version() -> str:
    import cryptography

    return cryptography.__version__


def check_hpke_rfc9180(checks: Checks, tool) -> None:
    """Section 6.5: reproduce shared_secret, key and base_nonce, and open encryptions[0]."""
    entry = slrec2_vectors.HPKE_RFC_ENTRY
    sk_r = ec.derive_private_key(int(entry["skRm"], 16), ec.SECP256R1())
    problems = []
    if tool._point(sk_r.public_key()).hex() != entry["pkRm"]:
        problems.append("pkRm")
    shared, key, base_nonce = tool.hpke_context(bytes.fromhex(entry["enc"]), sk_r, bytes.fromhex(entry["info"]))
    for name, value in (("shared_secret", shared), ("key", key), ("base_nonce", base_nonce)):
        if value.hex() != entry[name]:
            problems.append(name)
    e0 = entry["encryptions0"]
    pt = tool.hpke_open(
        bytes.fromhex(entry["enc"]),
        sk_r,
        bytes.fromhex(entry["info"]),
        bytes.fromhex(e0["ct"]),
        bytes.fromhex(e0["aad"]),
    )
    if pt.hex() != e0["pt"]:
        problems.append("encryptions[0]")
    checks.result("RFC 9180 test vector, DHKEM(P-256, HKDF-SHA256), HKDF-SHA256, AES-256-GCM, base mode", problems)


def check_tool(checks: Checks, tool_path: str, tool, manifest_path: str) -> None:
    """What the vectors cannot reach: limits with a faked length, the text view, the
    terminal guard, a file that changes while it is read, and usage errors."""
    with open(manifest_path) as f:
        manifest = json.load(f)
    vectors = {v["name"]: v for v in manifest["vectors"]}
    a = serialization.load_der_private_key(bytes.fromhex(manifest["keys"]["A"]["private_pkcs8_der_hex"]), None)
    keyring = {tool.kid_of(a.public_key()): a}
    base = base64.b64decode(vectors["complete-basic"]["object_b64"])
    record = vectors["complete-basic"]["cp_record"]
    work = tempfile.mkdtemp(prefix="slrec2-tool-")
    path, key_path, rec_path = (os.path.join(work, n) for n in ("rec.slrec", "a.pem", "rec.record.json"))
    with open(path, "wb") as f:
        f.write(base)
    write_pem(a, key_path)
    with open(rec_path, "w") as f:
        json.dump(record, f)

    # Section 10.7, with MAX_OBJECT_LEN faked below the object's length.
    saved = tool.MAX_OBJECT_LEN
    try:
        problems = []
        for limit in (len(base) - 1, 100):
            tool.MAX_OBJECT_LEN = limit
            v = tool.read_recording(path, keyring)
            if (v.structure, v.error, v.authenticity) != (
                "invalid",
                "limit_exceeded",
                "unanchored",
            ) or tool.exit_status(v) != 1:
                problems.append(f"limit {limit}: {v.structure} {v.error} {v.authenticity}")
            v = tool.read_recording(path, keyring, dict(record, sizeBytes=1 << 40))
            if (v.error, v.authenticity, v.mismatch_field) != (
                "limit_exceeded",
                "mismatch",
                "byte_len",
            ) or tool.exit_status(v) != 5:
                problems.append(f"limit {limit}, sizeBytes 2^40: {v.error} {v.authenticity} {v.mismatch_field}")
        tool.MAX_OBJECT_LEN = len(base)
        if tool.read_recording(path, keyring, record).structure != "complete":
            problems.append("an object exactly at the limit is refused")
    finally:
        tool.MAX_OBJECT_LEN = saved
    checks.result("limit_exceeded, with the length counted while streaming", problems)

    # Section 5.2: the tool checks the 0x04 prefix and the coordinate ranges itself. The
    # cryptography release in use may reject these encodings anyway, which would hide a
    # missing check, so run the two vectors against a point decoder that accepts the
    # hybrid form and unreduced coordinates, as some libraries do.
    descriptor = ec.EllipticCurvePublicKey.__dict__["from_encoded_point"]
    strict = ec.EllipticCurvePublicKey.from_encoded_point

    def lenient(curve, data):
        if len(data) == 65 and data[0] in (0x04, 0x06, 0x07):
            p = slrec2_vectors.P256_P
            x, y = int.from_bytes(data[1:33], "big") % p, int.from_bytes(data[33:], "big") % p
            data = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
        return strict(curve, data)

    problems = []
    ec.EllipticCurvePublicKey.from_encoded_point = staticmethod(lenient)
    try:
        for name in ("eph-hybrid-prefix", "eph-x-plus-p"):
            with open(path, "wb") as f:
                f.write(base64.b64decode(vectors[name]["object_b64"]))
            v = tool.read_recording(path, keyring)
            if (v.structure, v.error) != ("invalid", "malformed_header"):
                problems.append(f"{name}: {v.structure} {v.error}")
    finally:
        ec.EllipticCurvePublicKey.from_encoded_point = descriptor
        with open(path, "wb") as f:
            f.write(base)
    checks.result("enc prefix and coordinates are checked by the tool, not left to the library", problems)

    # --text: the terminal output only, with no control character but tab and newline (15.6).
    run = run_tool(tool_path, ["--key", key_path, "--record", rec_path, "--text", path])
    text = run.stdout.decode("utf-8")
    problems = []
    if run.returncode != 0 or "fichier-é.txt red\n" not in text or "Ωmega" not in text:
        problems.append(f"exit {run.returncode}, output {text[:80]!r}")
    if any((ord(ch) < 0x20 and ch not in "\t\n") or 0x7F <= ord(ch) <= 0x9F for ch in text):
        problems.append("a control character reached the output")
    if "ls" in text:
        problems.append("keystrokes were rendered")
    checks.result("--text renders output events with control sequences removed", problems)

    # --forensic with --text: an INCOMPLETE prefix rendered like a recording, exit status 9.
    problems = []
    cut_path = os.path.join(work, "missing-final.slrec")
    with open(cut_path, "wb") as f:
        f.write(base64.b64decode(vectors["missing-final"]["object_b64"]))
    run = run_tool(tool_path, ["--key", key_path, "--forensic", "--text", cut_path])
    text = run.stdout.decode("utf-8")
    if run.returncode != 9 or not text:
        problems.append(f"exit {run.returncode}, {len(text)} characters")
    if any((ord(ch) < 0x20 and ch not in "\t\n") or 0x7F <= ord(ch) <= 0x9F for ch in text):
        problems.append("a control character reached the output")
    run = run_tool(tool_path, ["--key", key_path, "--text", cut_path])
    if run.returncode != 4 or run.stdout:
        problems.append(f"without --forensic: exit {run.returncode}, {len(run.stdout)} bytes written")
    checks.result("--forensic --text renders an INCOMPLETE prefix; without --forensic nothing is written", problems)

    # R8: a header record that is not UTF-8 JSON without a BOM is reported as not conforming,
    # and the events after it are still shown.
    problems = []
    for name in (
        "local-header-bom",
        "local-header-nan",
        "local-header-infinity",
        "local-header-invalid-utf8",
        "local-header-encoded-surrogate",
        "local-header-utf16",
    ):
        bad_path = os.path.join(work, f"{name}.slrec")
        with open(bad_path, "wb") as f:
            f.write(base64.b64decode(vectors[name]["object_b64"]))
        run = run_tool(tool_path, ["--key", key_path, "--text", bad_path])
        stderr = run.stderr.decode("utf-8", "replace")
        if run.returncode != 2 or run.stdout.decode("utf-8") != "hi\n" or "the first is record 1" not in stderr:
            problems.append(f"{name}: exit {run.returncode}, stdout {run.stdout[:40]!r}")
    checks.result("--text reports a non-conforming header record (R8)", problems)

    # The raw payload is not written to a terminal.
    master, slave = pty.openpty()
    try:
        run = run_tool(tool_path, ["--key", key_path, "--record", rec_path, path], stdout=slave)
        os.close(slave)
        slave = None
        seen = b""
        while True:
            try:
                chunk = os.read(master, 65536)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)
    problems = []
    if run.returncode != 0 or b"sessionlayer" in seen or b"not written to a terminal" not in run.stderr:
        problems.append(f"exit {run.returncode}, {len(seen)} bytes on the terminal")
    checks.result("the raw payload is not written to a terminal", problems)

    # A file that changes between the verifying pass and the writing pass.
    v = tool.read_recording(path, keyring, record)
    with open(path, "wb") as f:
        f.write(base64.b64decode(vectors["forged-unanchored"]["object_b64"]))
    problems = []
    try:
        tool.write_payload(path, keyring, v, lambda pt: None)
        problems.append("a swapped object was written")
    except tool.ObjectChanged:
        pass
    with open(path, "wb") as f:
        f.write(base)
    checks.result("an object that changes while it is read is refused", problems)

    # The command line reads the object once. A file swapped at the path after the tool
    # has checked it (the window the writing pass used to read in) cannot reach the
    # output: what is written is the payload that was checked.
    forged = base64.b64decode(vectors["forged-unanchored"]["object_b64"])
    real_read = tool.read_recording

    def read_then_swap(source, *rest, **kw):
        verdict = real_read(source, *rest, **kw)
        with open(path, "wb") as f:
            f.write(forged)
        return verdict

    out, saved = io.BytesIO(), (sys.stdout, sys.stderr)
    wrapper = io.TextIOWrapper(out)
    tool.read_recording = read_then_swap
    sys.stdout, sys.stderr = wrapper, io.StringIO()
    try:
        status = tool.main(["--key", key_path, "--record", rec_path, path])
        wrapper.flush()
        written = out.getvalue()
    finally:
        tool.read_recording = real_read
        sys.stdout, sys.stderr = saved
        with open(path, "wb") as f:
            f.write(base)
    problems = []
    want = vectors["complete-basic"]["expected"]["payload_sha256_hex"]
    if status != 0 or hashlib.sha256(written).hexdigest() != want:
        problems.append(f"exit {status}, {len(written)} bytes written, not the payload that was checked")
    checks.result("an object swapped after it is checked cannot reach the output", problems)

    # Usage errors exit 64 and write nothing.
    bad_record = os.path.join(work, "dup.json")
    with open(bad_record, "w") as f:
        f.write('{"id":"a","id":"b"}')
    list_record = os.path.join(work, "list.json")
    with open(list_record, "w") as f:
        json.dump({"items": [record]}, f)
    problems = []
    for args in (
        ["--key", os.path.join(work, "missing.pem"), path],
        ["--key", key_path, "--record", bad_record, path],
        ["--key", key_path, "--record", list_record, path],
        ["--key", key_path, os.path.join(work, "missing.slrec")],
        ["--key", rec_path, path],
        ["--no-such-flag", path],
        [],
    ):
        run = run_tool(tool_path, args)
        if run.returncode != 64 or run.stdout:
            problems.append(f"{args}: exit {run.returncode}")
    checks.result("usage errors exit 64", problems)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tool", default=os.path.join(os.path.dirname(HERE), "decrypt_slrec.py"))
    parser.add_argument(
        "--vectors",
        action="append",
        default=[],
        metavar="MANIFEST",
        help="a manifest in the slrec-v2.md Section 16.2 format",
    )
    args = parser.parse_args()
    tool = load_tool(args.tool)
    checks = Checks()
    print(f"tool: {args.tool}, python {sys.version.split()[0]}, cryptography {_pyca_version()}", flush=True)
    check_hpke_rfc9180(checks, tool)
    generated = slrec2_vectors.build(tempfile.mkdtemp(prefix="slrec2-vectors-"))
    check_manifest(checks, args.tool, tool, generated, "")
    check_tool(checks, args.tool, tool, generated)
    for manifest in args.vectors:
        check_manifest(checks, args.tool, tool, manifest, f"[{os.path.basename(manifest)}] ")
    for note in checks.notes:
        print(f"NOTE {note}")
    print(f"{checks.passed} passed, {len(checks.failed)} failed")
    return 1 if checks.failed else 0


if __name__ == "__main__":
    sys.exit(main())
