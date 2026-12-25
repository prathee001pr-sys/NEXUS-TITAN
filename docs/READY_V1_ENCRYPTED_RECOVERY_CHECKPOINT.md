# Optional encrypted selected-account checkpoint

Install the optional recovery extra using python -m pip install -e '.[recovery]'.
The CI development extra includes the same maintained cryptography library.
Core installation still has no mandatory external runtime dependencies.

The host passes an independent randomly generated 32-byte key into
export_encrypted_checkpoint(book, new_private_directory, backup_key=key).
Use a securely managed key separate from the ledger signing key. Do not
log, publish, place in Git, or pass the key on a CLI command line.
The format is versioned magic + fresh random 96-bit nonce + AES-256-GCM
ciphertext/tag. Original ledger scope is authenticated as associated data.
A separately retained SHA-256 pins the encrypted bytes. Rehearsal requires
the same backup key, retained digest and original-scope book verifier.
Wrong key, altered ciphertext, unsupported envelope, different scope or
failed SQLite/history replay blocks recovery. No plaintext checkpoint is
published to the requested output directory. Temporary private plaintext
SQLite copies and process memory are still used; this is not secure
erasure or full-disk encryption. Protect the host, its temporary directory,
keys and original database. No password KDF, automatic key vault, key
rotation, active restore, failover or authenticated deployment is provided.
Old plaintext backup API remains explicitly available.

11 fabricated regression cases cover roundtrip, key/nonce/tamper/scope and
no overwrite. The legacy corruption test was also corrected to require
blocked public display and verify unchanged journal directly in SQLite.
Exact-head CI required. No main merge, paper or live authority.
