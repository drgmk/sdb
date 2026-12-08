# `sdb`

all your stars are belong to us

To check the configured remote catalogue services without opening a database:

```sh
sdb --config sdb.toml services check
sdb --config sdb.toml services check simbad vizier --json
```

Add spare hostnames under `[mirrors.check]` (see
[`sdb.example.toml`](sdb.example.toml)) to check them without enabling them
for imports. The command tests a small public query on each endpoint; a pass
does not guarantee that a large batch or download will succeed.

The review UI's **Catalogs** page runs the same probes with **Check now** and
shows the latest report for that server process.

`sdb update` reports its effective configuration and progress on stderr,
including which batch or local snapshot is taking time. Use the global
`--progress` flag when stderr is redirected, or `--quiet` to hide progress.
