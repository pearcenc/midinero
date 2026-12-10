"""Self-contained MS Money (.mny / MSISAM) parser.

The Java Jackcess dumper source, pinned decoder JARs, and pure
cadence/derivation logic all live under :mod:`app.mnymoney`.

* :mod:`app.mnymoney.schema` — pure decode/derivation constants + functions.
* :mod:`app.mnymoney.tables` — ``MoneyBook``, reads the dumped CSVs.
* :mod:`app.mnymoney.bills` — the "what am I committed to pay" view builder.
* :mod:`app.mnymoney.export` — runs the JVM dumper; fetches and verifies the
  pinned JARs against ``decoder-jars.json`` and compiles the dumper.
* :mod:`app.mnymoney.build` — ``python -m app.mnymoney.build``, the ahead-of-time
  build the container image runs so the runtime image needs only a JRE.
* :mod:`app.mnymoney.config` — paths + the pinned decoder lockfile.
"""
