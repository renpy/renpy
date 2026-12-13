#!/usr/bin/env python
# Generate an ML-DSA-65 key pair. The private key is written as a PKCS#8 PEM file and the public key as a
# SubjectPublicKeyInfo PEM file, as described in RFC 9881. Existing files are never overwritten.
#
# Usage: generate_mldsa_key.py <private.pem> <public.pem>

import argparse
import contextlib
import os
import pathlib
import stat
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import renpy.mldsakey


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("private", help="The file the private key is written to.")
    ap.add_argument("public", help="The file the public key is written to.")
    args = ap.parse_args()

    for path in (args.private, args.public):
        if os.path.lexists(path):
            ap.exit(1, f"{path} already exists, refusing to overwrite it.\n")

    if os.path.realpath(args.private) == os.path.realpath(args.public):
        ap.exit(1, "The private and public key files must be different.\n")

    key = renpy.mldsakey.SigningKey.generate()

    # The files this invocation has created, as (path, device, inode). A file that already existed is never one of
    # them, as O_EXCL fails instead of opening it. The identity lets the cleanup remove only the file it created, even
    # if the path has since been replaced or now resolves elsewhere.
    created: list[tuple[str, int, int]] = []

    def record(path: str, fd: int) -> None:
        """Records the file just created at `path`, which is open as `fd`."""

        status = os.fstat(fd)
        created.append((path, status.st_dev, status.st_ino))

    # Both files are created before either is written, so a failure to create the second leaves nothing behind.
    # O_EXCL fails if a file appears in the meantime. On POSIX, the private key is only readable by its owner; the
    # mode has no effect on Windows. O_BINARY keeps Windows from translating the newlines of the PEM.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)

    try:
        with contextlib.ExitStack() as stack:
            private_fd = os.open(args.private, flags, 0o600)
            record(args.private, private_fd)
            private_file = stack.enter_context(os.fdopen(private_fd, "wb"))

            public_fd = os.open(args.public, flags, 0o644)
            record(args.public, public_fd)
            public_file = stack.enter_context(os.fdopen(public_fd, "wb"))

            private_file.write(key.to_pem())
            public_file.write(key.verifying_key.to_pem())

    except BaseException:
        for path, device, inode in created:
            try:
                status = os.lstat(path)

                if stat.S_ISREG(status.st_mode) and (status.st_dev, status.st_ino) == (device, inode):
                    os.unlink(path)
            except OSError:
                pass

        raise


if __name__ == "__main__":
    main()
