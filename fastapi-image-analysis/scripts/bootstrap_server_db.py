"""Create uzi_image_analysis and its two roles on a remote PostgreSQL server.

    set SUPERUSER_PASSWORD=...
    python scripts/bootstrap_server_db.py --host db.prv.stage.buildyn.com
    python scripts/bootstrap_server_db.py --host ... --dry-run   # substitute, run nothing

Runs scripts/postgres_init.sql then scripts/postgres_app_role.sql against the
target, substituting the two password placeholders. This is the remote
equivalent of what docker/initdb/ does on first boot -- needed because those
hooks fire only on an empty data directory, and a server that already holds
other databases will never run them.

**Why the passwords are not sent as passwords.** The official postgres image
ships `ssl = off` (measured on db.prv.stage.buildyn.com: `SHOW ssl` -> off), so
`CREATE ROLE ... PASSWORD '<cleartext>'` would put both new secrets on the wire
in the clear. This computes the SCRAM-SHA-256 verifier locally and sends that
instead -- PBKDF2 output plus a salt, which the server stores verbatim and which
cannot be reversed. PostgreSQL accepts a verifier anywhere it accepts a
password, and where `password_encryption` is already scram-sha-256 the row that
lands in pg_authid is identical to what a cleartext CREATE ROLE would have
written. The cleartext never leaves this machine.

The format, RFC 5802 section 3 as PostgreSQL renders it in rolpassword:

    SCRAM-SHA-256$<iterations>:<b64 salt>$<b64 StoredKey>:<b64 ServerKey>

This does NOT make the rest of the session safe. The connection is still
plaintext, so the actual data copy -- scripts/migrate_to_cloud.py, which carries
every S3 selfie link in the corpus -- should wait for TLS on the server or go
through a tunnel. Turning TLS on is a server-side change plus a restart, which on
a shared box means coordinating with whoever else uses it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import io
import os
import secrets
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Not on PATH -- see the note in scripts/postgres_init.sql. A newer client
# against an older server is fine for psql; only pg_dump refuses that direction.
DEFAULT_PSQL = r"C:\Program Files\PostgreSQL\18\bin\psql.exe"

# (file, placeholder, which key in server.env.local supplies it)
JOBS = (
    ("scripts/postgres_init.sql", "__DB_PASSWORD__", "RECORD_DB_OWNER_PASSWORD"),
    ("scripts/postgres_app_role.sql", "__APP_PASSWORD__", "RECORD_DB_PASSWORD"),
)


def scram_verifier(password: str, iterations: int = 4096) -> str:
    """A PostgreSQL SCRAM-SHA-256 verifier for `password`, with a fresh salt.

    SASLprep normalisation is deliberately skipped: scripts/make_server_creds
    generates [A-Za-z0-9] passwords, for which SASLprep is the identity map. A
    password holding spaces or non-ASCII would need stringprep first, and would
    otherwise authenticate here and fail against a client that does normalise.
    """
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode("ascii")

    return (
        f"SCRAM-SHA-256${iterations}:{b64(salt)}"
        f"${b64(stored_key)}:{b64(server_key)}"
    )


def read_env(path: str, keys) -> dict:
    """The named keys out of a .env-shaped file, without importing anything."""
    found = {}
    for raw in io.open(path, encoding="utf-8"):
        line = raw.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() in keys:
            found[key.strip()] = value.strip().strip('"').strip("'")
    missing = [key for key in keys if key not in found]
    if missing:
        raise SystemExit(f"{path} is missing {', '.join(missing)}")
    placeholders = [k for k, v in found.items() if v.startswith("<")]
    if placeholders:
        raise SystemExit(
            f"{path}: {', '.join(placeholders)} is still a placeholder -- "
            f"generate the credentials first."
        )
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="the target server")
    parser.add_argument("--port", default="5432")
    parser.add_argument("--superuser", default="postgres")
    parser.add_argument("--psql", default=DEFAULT_PSQL, help="path to psql.exe")
    parser.add_argument(
        "--creds", default=os.path.join(REPO, "server.env.local"),
        help="gitignored file holding the two role passwords",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="substitute the verifiers and report, execute nothing",
    )
    args = parser.parse_args()

    superuser_password = os.environ.get("SUPERUSER_PASSWORD")
    if not superuser_password and not args.dry_run:
        raise SystemExit(
            "SUPERUSER_PASSWORD is not set. Export it rather than passing it as an "
            "argument, so it stays out of shell history and the process list."
        )

    creds = read_env(args.creds, [key for _, _, key in JOBS])
    print(f"target  {args.superuser}@{args.host}:{args.port}")
    print(f"creds   {args.creds}")

    env = dict(os.environ)
    if superuser_password:
        env["PGPASSWORD"] = superuser_password

    # Everything secret, for scrubbing anything psql echoes back on failure.
    secrets_seen = list(creds.values())

    for relative, placeholder, key in JOBS:
        source = os.path.join(REPO, relative)
        body = io.open(source, encoding="utf-8").read()
        if placeholder not in body:
            raise SystemExit(f"{relative} no longer contains {placeholder}")

        verifier = scram_verifier(creds[key])
        secrets_seen.append(verifier)
        body = body.replace(placeholder, verifier)

        print(f"\n=== {relative}")
        if args.dry_run:
            print(f"  dry run -- {placeholder} replaced with a {len(verifier)}-char "
                  f"SCRAM-SHA-256 verifier, fresh salt. Nothing executed.")
            continue

        # A temp file rather than stdin, so the \connect meta-commands these
        # files rely on work and psql's error line numbers stay meaningful.
        handle, temp = tempfile.mkstemp(suffix=".sql")
        os.close(handle)
        try:
            with io.open(temp, "w", encoding="utf-8", newline="\n") as out:
                out.write(body)
            proc = subprocess.run(
                [args.psql, "-h", args.host, "-p", args.port, "-U", args.superuser,
                 "-d", "postgres", "-v", "ON_ERROR_STOP=1", "--no-psqlrc", "-f", temp],
                env=env, capture_output=True, text=True,
            )
        finally:
            os.remove(temp)

        def clean(text: str) -> str:
            out = text or ""
            for secret in secrets_seen:
                out = out.replace(secret, "***")
            return out

        sys.stdout.write(clean(proc.stdout))
        if proc.stderr.strip():
            sys.stderr.write(clean(proc.stderr))
        if proc.returncode != 0:
            raise SystemExit(f"\n{relative} failed with exit {proc.returncode}. Stopped.")

    if args.dry_run:
        return 0

    print(
        "\ndone. Verify with:\n"
        "  SELECT datname, has_database_privilege('uzi_app', datname, 'CONNECT')\n"
        "    FROM pg_database WHERE datallowconn ORDER BY datname;\n"
        "uzi_app must be true for uzi_image_analysis and its _test only."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
