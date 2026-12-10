"""Build the MS Money decoder ahead of time: ``python -m app.mnymoney.build``.

The container image runs this during its build (story #0213), which is what
makes the runtime image need a JRE only — no ``javac``, no reachable Maven
Central, and no write to the application directory while a request is running.
A developer can run it too; a checkout that has not will still build on its
first import.

It exits non-zero on a digest mismatch, so a tampered or wrong artifact fails the
image build rather than being discovered when somebody tries to import a file.
"""

from __future__ import annotations

import sys

from app.mnymoney import config, export


def main() -> int:
    try:
        export.build()
    except export.DecoderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"decoder ready: {len(config.JARS)} pinned jar(s) verified in "
        f"{config.VENDOR}, MnyDump compiled into {config.BUILD / 'classes'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
