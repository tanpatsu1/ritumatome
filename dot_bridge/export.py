"""Synthetic-only proof for the ritumatome notification bridge; no network or site access."""
import base64
import hashlib
import json
import os
import re
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AAD = b"ritumatome-dot/v1"
OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=AAD)

def projection(items):
    result = {}
    for id_, it in items.items():
        def clean(value, size):
            text = re.sub(r"https?://[^\s]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[非表示]", str(value or ""))
            return re.sub(r"[\x00-\x1f]+", " ", text).strip()[:size]
        summary = clean(it.get("summary"), 300)
        if not summary or not clean(it.get("ttl"), 140):
            continue
        m = re.fullmatch(r"(\d{4})[/-](\d{2})[/-](\d{2}).*", str(it.get("deadline_raw") or ""))
        result[hashlib.sha256(str(id_).encode()).hexdigest()[:24]] = dict(title=clean(it.get("ttl"), 140), summary=summary, deadline="-".join(m.groups()) if m else None)
    return result

def delta(before, after):
    if before is None:  # Establish baseline without replaying historical notices.
        return []
    return [dict(id=id_, kind="new" if id_ not in before else "deadline", **notice)
            for id_, notice in sorted(after.items())
            if id_ not in before or notice["deadline"] != before[id_]["deadline"]]

def encrypt(public_key, notices):
    key, nonce = AESGCM.generate_key(256), os.urandom(12)
    packed = json.dumps(notices, ensure_ascii=False).encode()
    wrapped = public_key.encrypt(key, OAEP)
    return dict(zip(("key", "nonce", "payload"),
                    [base64.b64encode(x).decode() for x in (wrapped, nonce, AESGCM(key).encrypt(nonce, packed, AAD))]))

def decrypt(private_key, envelope):
    read = lambda field: base64.b64decode(envelope[field], validate=True)
    return json.loads(AESGCM(private_key.decrypt(read("key"), OAEP)).decrypt(read("nonce"), read("payload"), AAD))


def load_project(path):
    from pathlib import Path
    return projection(json.loads(Path(path).read_text(encoding="utf-8"))["items"])

def export(before, after, dest, public, run_id):
    from pathlib import Path
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    from datetime import datetime, timezone
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("Invalid run ID")
    path = Path(dest)
    existed = path.exists()
    journal = json.loads(path.read_text()) if existed else {"v": 1, "batches": []}
    if journal.get("v") != 1:
        raise ValueError("Unsupported feed")
    previous = load_project(before) if before and Path(before).is_file() else None
    current = load_project(after)
    notices = delta(previous if existed else None, current)
    if existed and (not notices or any(x["run"] == run_id for x in journal["batches"])):
        return
    public_key = load_pem_public_key(Path(public).read_bytes())
    prior_batches = journal["batches"][-29:]
    # Keep all delivery data inside authenticated encryption, including batch identity/timestamp.
    payload = {"run": run_id, "utc": datetime.now(timezone.utc).isoformat(), "notices": notices}
    prior_batches.append(dict(run=run_id, envelope=encrypt(public_key, payload)))
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps({"v": 1, "batches": prior_batches}, separators=(",", ":"))+"\n")
    temp.replace(path)

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Write only the encrypted Dot bridge journal.")
    for field in ("before", "after", "dest", "public", "run-id"):
        parser.add_argument("--"+field, required=True)
    args = parser.parse_args()
    export(args.before, args.after, args.dest, args.public, args.run_id)
