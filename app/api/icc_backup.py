# SPDX-License-Identifier: Apache-2.0
"""One encrypted file with everything ICC keeps outside Git (the /data volume): session and Git keys, NAS shared
secrets, iPSK keys, onboarding links, chats, runs, sign-in log, alert state. The config repository is included only
when it has no remote.

  Settings page of an administrator: Back up now        (asks for a passphrase)
  python3 /app/api/icc_api.py backup  > icc.backup      (passphrase: ICC_BACKUP_PASSPHRASE or prompt)
  python3 /app/api/icc_api.py restore < icc.backup      (into an empty /data; --force overwrites)

Format: "ICCBACKUP1\\n" + 16 bytes salt + 32 bytes HMAC-SHA256 of the rest + `openssl enc -aes-256-cbc -pbkdf2` of a tar.gz.
"""
import getpass
import hashlib
import hmac
import io
import os
import subprocess
import sys
import tarfile

DATA = os.environ.get("ICC_DATA_DIR", "/data")
MAGIC = b"ICCBACKUP1\n"
ITER = 600000
MIN_PASS = 12
SKIP_DIRS = {"repo", "lost+found", ".cache", ".ssh"}


def _openssl(args, data, passphrase):
    r = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", str(ITER), "-md", "sha256", "-pass", "env:ICC_BK", *args],
                       input=data, capture_output=True, env=dict(os.environ, ICC_BK=passphrase), timeout=300)
    if r.returncode:
        raise ValueError("openssl: " + r.stderr.decode(errors="replace").strip()[-200:])
    return r.stdout


def _mac(passphrase, salt, blob):
    return hmac.new(hashlib.pbkdf2_hmac("sha256", passphrase.encode(), b"icc-backup-mac" + salt, ITER), blob, hashlib.sha256).digest()


def files(include_repo):
    skip = SKIP_DIRS - ({"repo"} if include_repo else set())
    for top in sorted(os.listdir(DATA)):
        if top in skip or top.endswith(".tmp"):
            continue
        yield top


def create(passphrase, include_repo=False):
    if len(passphrase) < MIN_PASS:
        raise ValueError(f"Use a passphrase of at least {MIN_PASS} characters. Without it the backup cannot be opened.")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name in files(include_repo):
            t.add(os.path.join(DATA, name), arcname=name, filter=lambda i: i if (i.isfile() or i.isdir()) and not i.name.endswith((".tmp", ".lock")) else None)
    salt = os.urandom(16)
    blob = _openssl(["-salt"], buf.getvalue(), passphrase)
    return MAGIC + salt + _mac(passphrase, salt, blob) + blob


def restore(data, passphrase, force=False):
    """-> names restored"""
    if not data.startswith(MAGIC):
        raise ValueError("This is not an ICC backup.")
    body = data[len(MAGIC):]
    salt, mac, blob = body[:16], body[16:48], body[48:]
    if not hmac.compare_digest(mac, _mac(passphrase, salt, blob)):
        raise ValueError("Wrong passphrase, or the file is damaged.")
    os.makedirs(DATA, exist_ok=True)
    if not force and any(n not in SKIP_DIRS for n in os.listdir(DATA)):
        raise ValueError(f"{DATA} is not empty. Stop ICC and use --force to overwrite its files.")
    with tarfile.open(fileobj=io.BytesIO(_openssl(["-d"], blob, passphrase)), mode="r:gz") as t:
        names = t.getnames()
        t.extractall(DATA, filter="data")
    return names


def cli(args, include_repo):
    pw = os.environ.get("ICC_BACKUP_PASSPHRASE") or getpass.getpass("Backup passphrase: ")
    try:
        if args[0] == "backup":
            sys.stdout.buffer.write(create(pw, include_repo))
        else:
            print(f"restored {len(restore(sys.stdin.buffer.read(), pw, '--force' in args))} files to {DATA}")
    except ValueError as ex:
        sys.exit(f"error: {ex}")
