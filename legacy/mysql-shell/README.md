# Legacy MySQL and shell workflow

This directory contains the original `sdb` workflow as it stood before the
Python/SQLite implementation replaced it. It is retained as source history,
not as a supported or tested entry point.

The scripts were written to run from the repository root and call one another
through root-relative paths. Those paths have deliberately not been rewritten:
the exact runnable layout remains available from Git tag `v1.0.0` (also tagged
`legacy-shell`).

The bundle includes:

- MySQL bootstrap and configuration files;
- target, sample, catalogue, and photometry shell scripts;
- the Python raw-photometry and SIMBAD helpers;
- IDL conversion utilities; and
- the original operator notes in `howto.md`.

Do not use this code for the current service. Current operation is documented
under `docs/` and uses the installed `sdb` command.
