# Archived SDB workflow

The original shell/IDL/MySQL workflow is archived under
`legacy/mysql-shell/`. It is retained for reference but is no longer installed,
tested, or used by the current Python/SQLite service.

The exact pre-refactor, root-relative layout can be recovered from Git tag
`v1.0.0` (also tagged `legacy-shell`). This matters because several archived
scripts call one another by paths relative to the repository root; the archived
copy is not intended to remain executable in place.

## Archived bundle

- original documentation: `howto.md`;
- configuration and database bootstrap: `config.py`, `sdb.conf`,
  `sdb_insert_config`, `backup/initial-sdb.sql`, and `sql.sql`;
- target and sample maintenance shell scripts;
- SIMBAD, cross-identification, catalogue, and photometry ingestion scripts;
- `sdb_get_simbad.py` and `sdb_getphot.py`;
- CASSIS and IDL conversion helpers; and
- the historical `cat/alma_obs_sample.sql` snapshot.

The archive's own `README.md` describes its status and recovery point.

## Files deliberately kept current

`cat/submm_obs.txt` is not legacy data. It remains the source-controlled input
to the current curated-dataset workflow and must stay at that path. Generated
SQLite databases, rehearsal output, notebooks, bytecode, and build products are
also outside the legacy archive.
