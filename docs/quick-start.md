# `sdb` quick start

For `sdf` fitting and website documentation, see the separate `sdf` documentation
site when using the combined `sdb` server.

The old MySQL, shell-script, and Apache-directory workflow has been retired.
The authoritative implementation is the Python `sdb` CLI backed by SQLite.

## Environment

```sh
conda activate sdf
sdb --help
```

For persistent settings, copy `sdb.example.toml` to `sdb.toml` or
`~/.config/sdb/config.toml`. Project settings override user settings.

## Create or upgrade a database

```sh
sdb --database databases/sdb.sqlite init
```

Running `init` on an existing database applies pending Alembic migrations.
Back up authoritative SQLite databases before upgrading.

### Set your CLI username

Audited changes use the same registered username as the website. List the users
in the database you're working with, then set your username once:

```sh
sdb --database databases/sdb.sqlite user list
export SDB_ACTOR=you@example.com
```

For a new local database, register yourself with
`sdb --database databases/sdb.sqlite user add you@example.com`. No password is
needed for CLI attribution. Logging in to the website also requires a
matching entry in its password file.

`--actor USERNAME` overrides the environment variable for one command. For a
persistent default, set `actor` under `[operator]` in your personal config.
Audited commands generally suggest a reason when `--reason` is omitted.

## Add and update targets

```sh
sdb --database databases/sdb.sqlite add 'HD 12345'
sdb --database databases/sdb.sqlite --offline add --ra 10 --dec -20
sdb --database databases/sdb.sqlite update 'HD 12345'
sdb --database databases/sdb.sqlite status 'HD 12345'
```

Use `sdb import` for durable CSV/TSV ingestion and `sdb sample` commands for
named target collections.

Ensure the configured whole-catalog snapshots are available before an update:

```sh
sdb reference ensure
sdb reference ensure --check
```

## Review

```sh
sdb --database databases/sdb.sqlite review serve --sample SAMPLE
sdb --database databases/sdb.sqlite history TARGET
```

The localhost review workspace exposes current hierarchy, catalog,
photometry-assignment, fit-eligibility, lifecycle, and immediate-relative
context. Every mutation uses preview/apply with append-only audit history.

## Readiness and export

```sh
sdb --database databases/sdb.sqlite sample readiness SAMPLE
sdb --database databases/sdb.sqlite photometry fitting-groups --sample SAMPLE
sdb --database databases/sdb.sqlite photometry apply-proposals --all
sdb --database databases/sdb.sqlite export --sample SAMPLE \
  --output-dir exports
```

The output root is canonical rather than sample-owned: it contains one
directory named for the `sdb` ID of each fitting group. Each directory contains one
legacy-compatible IPAC input per physical or combined observation scope. Joint
packages add a small, hand-authorable `joint-fit.yml` mapping combined
observations to physical contributors; singleton packages need no YAML. There
is no additional `public` directory. The same command also accepts one
`TARGET` or `--all`. `sdf` consumes both this topology and optional portable
`spectra.yml` inputs. Every package also carries `identities.yml`, a
search-only list of the targets' known external identifiers. Changing those
aliases refreshes the `sdf` catalog index but does not make a scientific fit
stale.

To manage spectra, configure a separate asset store and import the original
reduced product before export:

```toml
[assets]
root = "/path/to/sdb-assets"
```

```sh
sdb spectra import spectrum.csv TARGET --contributors TARGET \
  --product-key local:one --source-id local:one --format csv \
  --instrument local
sdb spectra status TARGET
```

An old `sdb` asset tree can be migrated with a read-only preview followed by an
explicit apply:

```sh
sdb spectra import-legacy legacy.sql /old/sdb/spectra
sdb spectra import-legacy legacy.sql /old/sdb/spectra --apply
```

An official Spitzer observation log can be indexed once for fast,
proper-motion-aware local candidate searches:

```sh
sdb spectra index-spitzer spitzer_obslog.txt
sdb spectra search-spitzer TARGET
sdb spectra discover-spitzer TARGET
sdb spectra discover-spitzer --sample SAMPLE
sdb spectra discover-spitzer --all
```

Batch discovery prints aggregate counts by default so `--all` remains usable
for large databases. Add `--details` when the per-target AOR candidates are
needed in the command output; retained candidates are available later through
`spectra status` and the review UI either way.

## Verification

```sh
conda run -n sdf scripts/release-check.sh
```

Use `sdb COMMAND --help` for the current command contract. The fuller operator
guide is `docs/operations.md` in the working repository.
