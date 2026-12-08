# `sdb` operator guide

This guide covers routine operation of the Python `sdb`. Run `sdb --help` and
`sdb COMMAND --help` for the complete command syntax.

The Python port provides a tested SQLite identity and astrometry core,
versioned catalog and SIMBAD ingestion, append-only review decisions, durable
batch imports, system-aware photometry assignment, and `sdf`-compatible IPAC and
joint-fit exports.

## Files and configuration

`sdb` normally uses two SQLite files:

- The main database is authoritative for targets, astrometry, provider
  results, photometry, overrides, notes, samples, export state, and the cached
  ALMA archive. Back it up.
- The reference database contains downloaded catalog snapshots. It is large
  but rebuildable by fetching the registered snapshots again.

The source-controlled `cat/submm_obs.txt` file is authoritative for its
curated dataset. Export directories and sample manifests are generated
products and can be rebuilt from the databases.

Set the database paths once in the shell:

```sh
export SDB_DATABASE=/path/to/databases/sdb.sqlite
export SDB_REFERENCE_DATABASE=/path/to/databases/sdb-reference.sqlite
export SDB_CACHE_DATABASE=/path/to/databases/sdb-cache.sqlite
```

Explicit `--database`, `--reference-database`, and `--cache-database` arguments
override these variables. Commands default to `sdb.sqlite`,
`sdb-reference.sqlite`, and `sdb-cache.sqlite` in the current directory if none
is supplied.

General defaults can be stored in `~/.config/sdb/config.toml` and overridden
per project by `./sdb.toml`. Pass global `--config PATH` or set `SDB_CONFIG` to
use one exact file instead. See `sdb.example.toml` for the complete current
shape:

```toml
[reference]
providers = ["all"]
max_age_days = 30

[catalog]
providers = ["all"]

[export]
root = "/srv/sdb/seds/masters"

[assets]
root = "/srv/sdb/assets"

[mirrors]
simbad = "simbad.harvard.edu"
vizier = ["vizier.idia.ac.za", "vizier.cds.unistra.fr"]
```

The project file takes precedence over the user file. Explicit environment
variables still take precedence over TOML mirror and actor defaults.
`catalog.providers` is the direct provider coverage expected for each target
in the review workspace. Its default, `["all"]`, expands to all registered
remote and snapshot catalog providers. The Catalog coverage action previews
missing target/provider searches and skips every current result when applied.
It also normalizes photometry for older stored candidate detections from their
saved provider payload, without making a new provider request. Normalization
does not accept, assign, or export a candidate; those remain separate review
decisions.

The review server exposes a catalog-provider overview at `/catalogs` and the
same structured projection at `/api/catalogs`. It combines the provider
registry with the configured reference database, showing remote query policy,
bands and wavelengths, identifier/component conventions, provenance and
caveats, plus current snapshot hashes, retrieval times, table roles, and row
counts. It also reports current provider results, normalized measurement
counts, and stored releases from the main `sdb` database. These are deliberately
separate: a snapshot absent from the configured reference database cannot be
used for a new match, but catalog data already copied into the main database
remain available for review and export. The page displays the resolved
reference-database path to make a wrong working-directory default apparent;
use the global `--reference-database PATH` option when necessary.

JSON reports are indented by default for interactive inspection. Commands that
emit record streams, such as `review`, `runs`, `dirty`,
and hierarchy graph/review listings, remain JSONL so they can
be piped and filtered one row at a time. Use global `--compact-json` when a
single-line JSON object is preferable for scripts.

Remote provider mirrors can be selected with environment variables:

```sh
export SDB_SIMBAD_SERVER=simbad.harvard.edu
export SDB_VIZIER_SERVERS=vizier.idia.ac.za,vizier.cds.unistra.fr
```

`SDB_SIMBAD_SERVER` is applied to every new astroquery `Simbad()` client.
`sdb` extends Astroquery 0.4.11's built-in allowlist when an explicitly
configured compatible mirror is used, so `simbad.idia.ac.za` is supported as
well as `simbad.cds.unistra.fr` and `simbad.harvard.edu`. Values may be either
hostnames or full service URLs; `sdb` normalizes them to the hostname Astroquery
expects. `SDB_VIZIER_SERVERS` is an ordered comma-separated failover list;
the original singular `SDB_VIZIER_SERVER` remains supported. The primary is
passed explicitly to every new Astroquery client used by Gaia DR3, Tycho-2,
2MASS, whole-catalog snapshots, and other VizieR-backed providers. A failed
mirror is skipped for two minutes so one outage does not impose the HTTP
timeout on every provider. 2MASS and AllWISE automatically fall back to their
native IRSA/IPAC services when all usable VizieR mirrors fail. Gaia DR3 falls
back to a bounded synchronous source-ID lookup at the ESA Gaia archive. Set
`SDB_2MASS_BACKEND=irsa` or `SDB_ALLWISE_BACKEND=irsa` to select IRSA directly.

The review and `sdf` catalog servers expose stable `/external/simbad/...` and
`/external/vizier/...` links. They resolve the configured mirror when clicked,
so changing a mirror and restarting the services updates existing live pages
without re-importing data or rebuilding fitting packages. Standalone generated
HTML uses a direct mirror-aware URL because it has no redirect service. VizieR
catalog and row links are reconstructed from catalog/table/identifier
provenance; unrelated archives and CDS ReadMe downloads retain their own URLs.

## Install and initialise

Python 3.12 or newer is required. In the intended environment:

```sh
python -m pip install -e '.[test]'
sdb init
```

`sdb init` creates an empty database or upgrades an existing database to the
latest Alembic revision. Back up an existing main database before upgrading.

## Add and update targets

Add a resolvable name, or explicit coordinates if no service knows the source:

```sh
sdb add 'HD 107146'
sdb add --ra 183.13696 --dec 9.48539 --epoch 2000
sdb status TARGET
sdb update TARGET
```

Named stellar components are not deduplicated merely because SIMBAD returns a
shared parent/system alias. The resolved SIMBAD main identity and component
label are checked against the existing target's primary identity before alias
or proximity deduplication. Normally the more precise epoch-2000 coordinates
give A, B, and AB distinct positional `sdb` IDs. If two real identities round to
the same positional ID, the later component receives a stable qualifier such
as `sdbid-v3-...-A`; a repeated import of that component finds the qualified
target. Component-specific aliases accidentally attached during an earlier
collapsed import are moved to the newly created component.

`sdb update TARGET` fills missing current results. It does not repeat current
successful or genuine no-match results unless `--force` is used. Restrict work
with `--providers`, for example:

```sh
sdb update TARGET --providers simbad,gaia_dr3,2mass,allwise
sdb update --all --workers 6
sdb update --sample nearby-stars --workers 6
```

Gaia uses bounded concurrent VizieR source-ID lookups. VizieR-backed 2MASS,
AllWISE, and Tycho-2 submit bounded multi-position cones rather than one request
per target. `--chunk-size` controls the outer update batch; provider adapters
further bound individual remote requests so large samples do not create
unbounded payloads.

Downloaded reference catalogs are applied locally. A missing snapshot is
reported rather than fetched implicitly. AllWISE uses a wider review cone than
its automatic acceptance radius: wide-cone rows are retained for review context
and plotting, but are marked review-only and cannot be auto-accepted or
normalized into photometry. In review HTML these appear as muted grey open
markers with status `review_neighbour`, distinct from rejected candidates.

For a target list, import CSV or TSV with a `name` column, `ra` and `dec`, or
`ra_deg` and `dec_deg`. Extra columns are retained:

```sh
sdb import targets.csv --refresh simbad,gaia_dr3,tycho2,2mass,allwise \
  --workers identity=2 --workers simbad=2 --workers 2mass=4
sdb import-status RUN_ID
sdb resume RUN_ID
sdb retry RUN_ID --failures transient
```

Imports are durable. Resume an interrupted run; retry only failures rather
than importing the file again.

## Review and correction

Inspect target and provider state before overriding a decision:

```sh
sdb status TARGET
sdb runs TARGET
sdb runs TARGET --provider simbad
sdb review matches
sdb review catalog-matches
sdb review iras-families
sdb review-view TARGET --output review.html
sdb review-view TARGET --output review.html --open
```

`sdb review-view` writes a standalone Plotly HTML sky plot for one target. It
shows the target position, nearby `sdb` targets, identity candidates, catalog
candidate rows, SIMBAD metadata position, hierarchy candidates, and WDS/CCDM
separation/PA geometry; catalogues with no candidate rows are not plotted.
Displayed positions are epoch 2000.0 where possible. When a
candidate row is stored at another epoch and lacks its own PM, the view
propagates it with the target PM as a counterpart hypothesis and records that
choice in the point details. Proper-motion vectors for `sdb` targets are ten-year
red line traces with their own legend item. Catalog/identity candidates stored
away from epoch 2000.0 get an orange dotted line from their native catalog epoch
position to the displayed epoch-2000 position when a native or assumed PM is
available. A faint 2 arcsec circle marks the `sdb` position; recognized source
position uncertainties are drawn as faint ellipses. Hierarchy structure is
drawn as dashed component-link lines, not as proper-motion vectors. For CCDM,
component coordinates are treated as epoch-2000 positions, so links connect the
reference component to the concerned component when sibling records are
available; rows such as `rComp=B, Comp=C` are anchored on B. For WDS-style pair
records, component labels are normalized similarly, so `AB`, `AC`, and `BC`
are interpreted as `A→B`, `A→C`, and `B→C`; VizieR sexagesimal
`RAJ2000/DEJ2000` values are parsed as the reference-component coordinate, and
the endpoint from separation/position angle is used as the concerned-component
review location. Multi-component WDS references such as `AB,C` anchor the link
at the midpoint of the referenced group before applying the `C` separation and
position angle. Plotly provides zoom, pan, hover, legend toggles, and image
export; the annotations button hides or shows source labels without hiding PM
vectors. Sources are colored by status:
green for accepted, orange for match/ambiguous, blue for rejected, and muted
grey open markers for review-neighbour catalog rows retained as context but not
automatically assigned. The plotted item list is ordered by separation. The page uses separate columns for
the sky plot, the plotted item list, and the selected-point details. Clicking a
point or list item selects it and dims unrelated sources and PM/path/hierarchy
lines; clicking empty sky clears the selection. Selected details show
photometry, catalog attributes, hierarchy component metadata, PM, positional
uncertainty, candidate IDs, run IDs, scores, epochs, and separation values that
can be used by future override commands. The photometry-beam button overlays
approximate resolution circles/ellipses for the selected catalog point only;
multiple bands are drawn as concentric traces. These overlays are review aids,
not authoritative instrument footprints: the stored resolution value is treated
as a full width, so FWHM-like metadata is plotted with radius `width/2`.

Identity, catalog-match, photometry, and curated-dataset corrections are
append-only. For audited CLI writes, set the same username you use on the website:

```sh
sdb user list
export SDB_ACTOR=you@example.com
```

The CLI uses `--actor`, then `SDB_ACTOR`, then the active TOML config's
`[operator].actor`. Keep the default in personal config or your shell, not in
shared project config. If you use an explicit `--config` for a shared deployment
file, prefer `SDB_ACTOR`; explicit configs replace the normal user-file lookup.
The username must be registered and enabled in the database selected by
`--database`. This is attribution, not login: database access is controlled
by filesystem permissions, and the CLI does not verify a password. Read-only
commands, catalogue refreshes, and exports don't need a human username.

Commands and review previews generate a contextual reason when `--reason` is
omitted. The local review UI pre-fills that suggestion and leaves it editable.
Examples:

```sh
sdb override-catalog-match CANDIDATE_ID
sdb photometry exclude TARGET WISE3P4 --provider allwise
sdb photometry overrides TARGET
sdb photometry review TARGET
sdb photometry review-queue --sample binaries_bmy
sdb photometry review-queue --all --provider allwise --format jsonl
sdb photometry review-html --sample binaries_bmy --workers 4 --output-dir reviews/binaries_bmy
sdb photometry assign MEASUREMENT_ID 'HD 12345 A' --role contributor \
  --reason 'resolved component measurement'
sdb photometry assign MEASUREMENT_ID 'HD 12345 B' --role contributor \
  --reason 'unresolved flux contains both components'
sdb photometry fitting-groups --view assignments 'HD 12345 A'
sdb photometry assignment-history 'HD 12345 A'
sdb photometry proposals 'HD 12345'
sdb photometry proposals 'HD 12345' --details
sdb photometry unassign MEASUREMENT_ID 'HD 12345 B' --role contributor \
  --reason 'higher-resolution image resolves B out'
```

To inspect the relatively rare manual interventions for a target and its
imported system members, build a normalized history on demand:

```sh
sdb history TARGET
sdb history TARGET --target-only
```

The underlying typed domain action tables remain authoritative; this command
joins and sorts them only for the requested report.

`photometry review-queue` lists rows needing attention across a target, sample,
or the whole database. It reports accepted measurements predicted to be
blended/system/ambiguous, unaccepted catalog neighbours, and shared-source rows.

Photometry review has three independent concerns, each with one command family:

- **Ownership** — which target(s) the light belongs to — is recorded with
  `photometry assign`/`unassign` (see below). Use it for component, system, or
  blended interpretations: a component measurement gets one contributor, an
  unresolved blend gets several contributors and/or a composite scope.
- **Fit eligibility** — whether `sdf` should fit a measurement — is controlled
  only by `photometry include`/`exclude`. Excluding writes `exclude=1` and an
  `Override:REASON` note in the exported IPAC file.
- **Candidate triage** — whether a nearby catalog row is even this target's — is
  handled through the catalog-match review/override commands; a row that is not
  this target's light should simply be excluded from the fit.

Ownership and eligibility are deliberately separate: a measurement can be
correctly owned by a component and still be excluded from fitting for a quality
reason, and vice versa.

`photometry review-html` writes an `index.html` plus one interactive review page
per selected target. The index highlights the same review-queue signals; a
`--provider` filter limits those index signals, but each target page still shows
the full sky/context view so it remains useful as a general SED-page link.
Independent pages use four worker processes by default; use `--workers 1` for
serial troubleshooting.

`photometry assign` supplies the many-to-many layer needed by blended systems:
one stored measurement may contribute to A and B, while other measurements may
belong to only one component or to a composite target such as AB. The normalized
measurement's original target remains its ingestion provenance; assignments are
the current scientific interpretation. Assigning and unassigning update that
current projection but append every action to audit history. These assignments
are shown in system context, but deliberately do not alter the current legacy
IPAC export yet.

`photometry proposals` is read-only and summary-first: its normal output shows
provider/confidence/comparison counts and targets requiring review. Add
`--details` for the full per-measurement proposal rows. For resolved
measurements it first uses
an exact catalog-source identifier present among the target's SIMBAD aliases,
then a conservative positional comparison. For system/blended measurements it
proposes physical contributors lying within one stored full-width catalog
resolution and retains an identified or origin composite as `composite_scope`.
Detailed output includes every candidate separation and the current assignments;
identifier conflicts, multiple equally plausible resolved components, missing
resolution, and inactive targets remain visible rather than being guessed.
Review HTML shows the same proposals in its system column. Accept a conclusion
explicitly with one or more `photometry assign` commands.

`photometry apply-proposals` is the conservative batch counterpart. It is a
dry-run unless `--apply` is supplied and accepts one target system, a sample,
or all active targets:

```sh
sdb photometry apply-proposals 'HD 12345'
sdb --progress photometry apply-proposals --sample binaries_bmy
sdb --progress photometry apply-proposals --all
sdb photometry apply-proposals --sample binaries_bmy --details
sdb photometry apply-proposals --all --apply \
    --reason 'reviewed binaries rehearsal policy'
```

High-confidence proposals are eligible even when provider quality rules mark
the measurement excluded: assignment records what object or scope was measured,
while exclusion independently controls whether `sdf` fits it. The exclusion is
retained in IPAC output (`exclude=1`) for plotting/review. If inspection shows
that it is usable, `sdb photometry include TARGET BAND --provider PROVIDER
--actor ... --reason ...` records an audited inclusion override; `exclude`
reverses that conclusion later.

Repeated encounters with the same canonical measurement are consolidated;
inconsistent system views, lower-confidence matches, and any current assignment
not present in the proposal are skipped. Apply mode writes only missing
target/role pairs through the audited assignment service, so rerunning it does
not append duplicate actions. It never removes or replaces a current assignment
and still does not change legacy per-target IPAC export behavior.

Inspect the joint-fitting graph implied by accepted assignments with:

```sh
sdb photometry fitting-groups 'HD 12345'
sdb photometry fitting-groups --sample binaries_bmy
sdb photometry fitting-groups --all
```

This command is read-only. Physical targets are model nodes; included
measurements assigned to several contributors connect those targets into one
fitting group. Composite targets such as AB remain measurement scopes rather
than extra photospheric models. Excluded measurements are retained as context
but do not connect groups unless a `photometry include` override makes them fit
eligible. A composite-scope measurement with no active physical contributor is
reported explicitly as unresolved.

After applying proposals, summarize system-level blockers without changing the
database:

```sh
sdb photometry fitting-groups --view readiness 'HD 12345'
sdb photometry fitting-groups --view readiness --sample binaries_bmy
sdb photometry fitting-groups --view readiness --all --format json
```

The report groups measurements by scope target and catalog detection. A
confirmed composite with no contributors is distinct from an `unspecified`
target that merely needs its physical/composite role reviewed. Each row lists
providers and bands, imported physical system members, and the current
immediate SIMBAD-relative preview, including importable stellar relatives and
context-only groups or planets. The command does not import those relatives or
alter lifecycle roles and assignments.

For repeated system-photometry decisions, install the optional local review
UI and open the sample review dashboard:

```sh
pip install -e '.[review]'
sdb review serve --sample binaries_bmy --open
```

The server binds to `127.0.0.1` by default and deliberately refuses non-local
bind addresses. A target workspace embeds the established Plotly sky/system
review, retaining its plotted-item list, point details, hierarchy, proper-motion
vectors, beam overlays, and system photometry matrix. Selecting a plotted
catalog source that has normalized photometry opens a side drawer for that one
canonical detection; identity, hierarchy, and other non-photometric points
remain read-only. The drawer groups its bands, starts from their current
contributor/composite-scope assignments, and lets the reviewer preview a
complete change before applying it.

Apply records the authenticated username on the hosted review site. For
localhost review without login, use `--actor`, `SDB_ACTOR`, or
`[operator].actor` to pre-fill the actor. The reason defaults to the preview's
contextual suggestion. Apply checks that the database has not changed since
preview, writes append-only audit actions, and marks affected targets dirty for
export. Provider quality exclusions are displayed and preserved:
ownership review does not silently make excluded photometry fit eligible.

If different bands in one detection currently have different ownership, the
page warns about the mixed state and initially selects only assignments common
to every displayed band. Assignment and lifecycle previews lead with a compact
human-readable summary of context, grouped changes, exclusions, and warnings;
the complete JSON remains available under **Technical details**.

When current SIMBAD metadata contains immediate relatives, the system column
offers **Review or import SIMBAD relatives**. Its dialog previews every direct
parent/child classification. Likely stellar components are selected by default;
the operator can choose exactly which importable rows to import or reconcile
before actor/reason confirmation. Relationships with warning evidence, such as
a group-like name or more than 10 arcmin separation, remain selectable but begin
unchecked. Moving groups, clusters, planets, disks, and unknown types remain
visible but cannot be selected, and expansion never recurses into relatives of
newly created targets. Apply validates the selected relationship IDs against the
preview token and is unavailable when the server was started with `--offline`.

On a wide screen the live workspace uses four primary columns: system context,
hierarchy, and provider components; the square sky view; the plotted-item
list; and the system photometry matrix. All four tracks stretch in a `2:6:3:3.5`
ratio up to a 2100 px workspace cap. Wider windows therefore leave room for the
assignment drawer to shift the centered workspace without stretching or
compressing its columns. The Plotly view follows the middle track while staying
square. Its automatic sky radius is at least 60 arcsec and expands to include
explicit target-system members, with a 600 arcsec cap so very wide systems do
not make the useful central structure unreadably small. Narrower windows
collapse the matrix below the other columns.
Selected-point details sit below the plot, split into
compact and descriptive columns. Matrix rows lead with the band and use the
adapter's full catalog source name, such as `2MASS J...`, `AllWISE J...`,
`Gaia DR3 ...`, or `TYC ...`, without shortening it. The target-label and
selected-source beam controls remain immediately above the plot. Hover the
`ⓘ` beside a matrix measurement or an assignment cell to see
the automatic proposal confidence, reason, and comparison without expanding a
second proposal list. Selecting a photometric point docks the audited
assignment editor at the right and shrinks the sky workspace, so the selected
point details remain readable while making a decision. Display values use two
decimal places, retaining additional decimals for small non-zero quantities;
stored catalog and audit values are unchanged.

The selected-detection drawer shows the current effective eligibility and its
basis beside every band. Choose **Include in fit/export** or **Show but exclude
from fit**, then use the separate fit-eligibility preview and apply controls.
This appends audited target/provider/band overrides for the measurement's
origin target; it does not change ownership or erase the provider quality
state. Actor and reason are shared with the assignment editor, but assignment
and eligibility are deliberately applied as separate atomic decisions.

The dashboard contains every current sample target, including targets whose
ownership is clean, targets with no current photometry, and inactive targets.
Its default **actionable** view derives fast classifications from current
canonical catalog encounters and accepted ownership: scope/lifecycle blockers,
mixed ownership among bands of one detection, wholly unassigned detections,
excluded-only unassigned context, and no-current-photometry targets. Choose
**all** or **clean** to inspect the rest. Detailed positional, identifier,
hierarchy, and resolution proposals are intentionally computed only after a
target is opened; doing that for the complete rehearsal on every navigation
would be much slower.

The index can also be filtered by priority, target role, classification,
provider, or free-text target/band/action search, and is paged in bounded sets
of 50, 100, or 250 rows. The server keeps one queue index in memory while
detailed target workspaces continue to read current SQLite state. Successful
UI decisions refresh affected queue rows; changes made by another process are
detected and rebuild the index on the next index/API visit. Opening a row
carries the filters and its full filtered-queue position into the workspace.
**Previous** and **Next** move through that filtered view and show the current
position. If an applied decision removes the current target from the view, its
saved queue position is used after reload so **Next** points to the row that
moved into its place. Returning to **readiness queue** preserves the active
filters.

The target header independently offers **Decide target role** when lifecycle
role is still unspecified. In this terminology, `physical` means “fit one
photospheric model for this database target”; it does not assert that the
object is a single star. A known but wholly unresolved AB system can therefore
be physical when one combined-light model is the intended approximation, while
WDS/CCDM multiplicity remains recorded as hierarchy context. `composite` means
“measurement scope only”: the target is not a model node and its measurements
must ultimately name separately imported physical contributors. Do not mark an
AB target composite merely because WDS reports multiplicity if A and B are not
going to be represented as contributor targets; that would deliberately leave
the fitting graph unresolved.

The review order is deliberately forgiving. If automatic proposals were
accepted while an undecided target was provisionally used as its own
`composite_scope`, subsequently marking that target `physical` atomically
reconciles those self-scope rows to `contributor` assignments and records both
sides in the assignment audit trail. A reviewer therefore does not need to
undo and reapply the same photometry by hand. The reverse transition is not
automatic: changing a physical target to a composite requires choosing its
actual physical contributors and remains an explicit photometry decision.

`sdb export TARGET --output-dir ROOT` writes one directory per fitting group.
Each physical or combined observation scope gets one rawphot file, so A-only,
B-only, and unresolved AB measurements are each represented exactly once. A
joint directory also contains a deliberately small `joint-fit.yml` that maps
only combined observation IDs to their physical model contributors:

```yaml
version: 1
observations:
  sdbid-v3-example-AB:
    - sdbid-v3-example-A
    - sdbid-v3-example-B
```

An observation omitted from this mapping contributes to the same-named model;
singleton packages therefore need no YAML file. Detailed assignment evidence
and audit history remain queryable from the database and
`sdb photometry fitting-groups`; they are not copied into the portable fitting
contract. Every package-exported rawphot file contains `sdf_package='.'`, so
the directory remains an explicit package even when it has several rawphot
members but needs no `joint-fit.yml`. When spectra are present it also contains
`spectra_manifest='spectra.yml'`; the manifest, rather than the rawphot file,
keeps product, segment, and contributor details. Standalone legacy rawphot
exports omit both package pointers. Each package also contains an
`identities.yml` list of known external identifiers. `sdf` uses this only for
catalog search, so adding a name does not invalidate an otherwise current fit.
The root run manifest records operational paths, hashes, selection,
failures, and the complete membership of every sample represented by at least
one target in the export root. Sample views are therefore available to `sdf`
whether the latest run selected a target, a sample, or `--all`. `--sample NAME`
and `--all` use the same layout; samples select targets but do not own copies of
their files. There is no `public` layer.

The interactive review workspace includes a read-only measurement-assignment
matrix. Its columns are imported physical and composite system targets; its
rows are current catalog bands. Every cell keeps accepted `current_roles`
separate from read-only `proposed_roles`, along with identifier and positional
evidence. In the rendered matrix, green checks mean current and proposed
ownership agree, orange plus signs are
unaccepted proposals, blue dots are current-only assignments, red exclamation
marks are disagreements, and muted dots are positional/identifier candidates.
Provider detections are stored canonically by catalog release and stable
detection key. If refreshes against several targets encounter the same source,
the matrix therefore shows one measurement row with all encounter targets
listed; the raw query rows remain separate audit records. An `xN`/warning
marker is retained for migrated legacy duplicates or genuinely conflicting
adapter keys, but normal repeated refreshes do not create duplicate flux rows.
The matrix does not change assignment or export state.

## Hierarchy and multiples

Hierarchy commands record binary/multiple structure separately from photometry.
The current implementation is manual and local; WDS, CCDM, and SIMBAD
relationship imports are intended to write the same tables.

```sh
sdb hierarchy create-system 'HD 12345 system' --primary 'HD 12345 A'
sdb hierarchy add-member 'HD 12345 system' 'HD 12345 B' --component B
sdb hierarchy add-relationship --type pair --system 'HD 12345 system' \
  --primary 'HD 12345 A' --secondary 'HD 12345 B' --component AB \
  --separation 3.4 --pa 91 --epoch 2026.5 \
  --reason 'WDS/manual check'
sdb hierarchy status 'HD 12345 A'
sdb hierarchy target-state 'HD 12345 A'
sdb hierarchy set-target-state 'HD 12345' --role composite \
  --state system_only \
  --reason 'retain AB for unresolved measurements and joint fitting'
sdb hierarchy set-target-state 'HD 12345 B' --role physical \
  --state active --reason 'resolved stellar component'
sdb hierarchy relatives 'HD 12345 B'
sdb hierarchy import-relatives 'HD 12345 B' \
  --reason 'import immediate stellar SIMBAD family'
```

The hierarchy layer is designed to support WDS/CCDM-style pair records with
component labels, separation, position angle, and measurement epoch. Its purpose
is to let later catalog refreshes and exports decide whether a photometric
measurement is component-level, system-level, blended, or ambiguous, especially
when IR resolution is much lower than optical resolution.

Target lifecycle records are also append-only. `role` says whether a target is
a physical component, a composite/system target, or not yet classified. `state`
controls the intended scientific lifecycle (`active`, `system_only`,
`review_only`, `suppressed`, `superseded`, or `archived`). For now these states
are review metadata and appear in `sdb status` and system context; they do not
silently remove targets from exports. That separation lets the system model be
reviewed before an explicit export policy is introduced.

`hierarchy relatives` is a read-only preview of the current SIMBAD parent and
child rows. It labels immediate stellar or substellar relatives as importable,
keeps clusters, moving groups, planets, and disks as context, and leaves
unknown object types for review. Run a SIMBAD provider update first if the
target has no current metadata.

SIMBAD relationship type takes precedence over a generic stellar marker when
the related object also has a specific non-stellar type. In particular, a
`Pl?` planet candidate remains contextual and does not by itself turn an
otherwise ordinary host into a composite photometry target.

`hierarchy import-relatives` performs that bounded expansion. It does not
follow the newly imported targets recursively: it imports only the previewed
stellar rows, reconciles existing targets by SIMBAD identity and conservative
component-aware position, creates or reuses one system, and records lifecycle
and parent/child evidence. This gives the same system arrangement when a
component is imported before its composite parent; the explicit actor and
reason are retained in the audit records. Successful imported or reconciled
relatives then receive the configured provider coverage, followed by matching
against stored WDS/CCDM snapshots. Existing current provider results are
retained; no forced refresh is performed.

Downloaded WDS or CCDM snapshots can be imported locally:

```sh
sdb hierarchy source fetch wds
sdb hierarchy source fetch wds --refresh-cache
sdb hierarchy source fetch wds --no-cache
sdb hierarchy source fetch ccdm --release I/274-2026-local
sdb hierarchy source fetch wds --file /path/to/wds.txt --release 2026.5
sdb hierarchy source fetch ccdm --file /path/to/ccdm.tsv --release I/274-2026-local
sdb hierarchy source list --provider wds
sdb hierarchy summary --provider wds --source-id 12
sdb hierarchy match wds --source-id 12 --radius 30
sdb hierarchy candidates --provider wds
sdb hierarchy accept-candidate 34 --system 'HD 12345 system' \
  --type pair --reason 'WDS ID and position agree'
sdb hierarchy reject-candidate 35 --reason 'nearby component mismatch'
```

`fetch` uses VizieR catalogs `B/wds` and `I/274`, respecting
the configured VizieR mirror list. It checks the snapshot cache first, using
`SDB_CACHE_DATABASE` or `--cache-database`; pass `--refresh-cache` to force a
new VizieR download or `--no-cache` for one direct uncached fetch. For CCDM,
prefer `fetch` over raw `ccdm.dat.gz` imports:
VizieR adds `RAJ2000`, `DEJ2000`, and `CooFlag` columns that are not present in
the raw fixed-width file. Raw CCDM import remains useful for local rehearsals,
but its coordinate quality is more variable. For WDS, the recorded release is
derived from ReadMe version/update/date text when possible, otherwise from a
stable ReadMe digest. Both fetch and import store source checksum, release, raw
rows, parsed component labels, reference components, epochs, separation,
position angle, magnitudes, and approximate coordinates from WDS/CCDM-style
identifiers when explicit coordinates are absent. Importing a snapshot does not
yet associate records with targets; that matching/review step is intentionally
separate. WDS records whose notes include `X` are skipped at import because
WDS ReadMe Note 4 marks these pairs as dubious.

`hierarchy match` refreshes candidate rows for imported WDS/CCDM records. It
first checks existing target aliases such as SIMBAD-provided `WDS ...` or
`CCDM ...` names, then adds nearby epoch-2000 positional candidates inside the
requested radius. CCDM positions with only a coarse identifier-derived
coordinate, or VizieR `CooFlag > 0`, are kept for review display but are not
used as automatic positional evidence. `hierarchy summary` reports source
sizes, matched and ambiguous record counts, and candidate counts by
method/status; `hierarchy candidates` prints one JSON row per candidate with the
method, score, separation, and reason.

`accept-candidate` marks a candidate accepted, appends an action-history row,
and creates a source-backed relationship evidence row tied to the original
WDS/CCDM record. If `--system` is supplied, the system is created if needed and
the target is added as a member. `reject-candidate` marks a candidate rejected
and records the reason without deleting provider rows or candidate evidence.

`sdb hierarchy status TARGET --scope provider` and the hierarchy section of
`sdb status TARGET` also include a read-only `photometry_context` preview. This compares current
measurement resolution metadata with nearby hierarchy separations and flags
bands that are likely blended at the catalog resolution. The preview does not
yet alter exports; it is intended to make the hierarchy/blending policy visible
before `sdf`-facing behaviour changes.

For sample-level triage, use `hierarchy review-queue --view blend`:

```sh
sdb hierarchy review-queue --view blend --sample binaries_bmy
sdb hierarchy review-queue --view blend --sample binaries_bmy --provider allwise --blended-only
sdb hierarchy review-queue --view blend --all --review-required
sdb hierarchy review-queue --view blend --sample binaries_bmy --format jsonl
```

The command prints a compact table by default, with one row per target and
columns for assignment status, nearest hierarchy separation, predicted
ownership-scope counts, affected bands, and the recommended review action.
Stored and predicted photometry share one vocabulary. `ownership_scope` is one
of `component`, `system`, `shared`, or `ambiguous`; `blend_state` is one of
`clear`, `blended`, `ambiguous`, or `unknown`. Provider-specific and computed
evidence is kept separately in `blend_reason` or `predicted_blend_reason`.
The per-band JSON includes the stored values plus derived
`predicted_ownership_scope`, `predicted_blend_state`,
`predicted_blend_reason`, and `scope_reason` fields. Predictions are review
interpretations only; they do not yet
change stored measurements or IPAC export behaviour. `status --scope system` and the
review HTML also expose current-run raw catalog neighbourhood summaries, such
as AllWISE `nb`, nearest-source/proximity values, contamination flags, and
photometric quality flags when the provider payload contains them. Use
`--format jsonl` for one compact JSON row per target, or `--format json` for a
pretty-printed JSON list. `--blended-only` first skips targets with no current
matching photometry, then reports only targets with at least one band predicted
to be blended by the hierarchy/resolution preview.

For a larger real-data check, first rebuild the base binaries rehearsal
database from a clean SQLite file:

```sh
conda run -n sdf scripts/rehearse-binaries-bmy.sh
```

This imports `tests/data/binaries_bmy_targets.csv`, creates the `binaries_bmy`
sample, and writes `base-report.md` plus JSON summaries under
`rehearsals/binaries_bmy/`. The import identity stage batches SIMBAD name
resolution when the live provider supports it, so the base run still records
SIMBAD aliases from resolved names. Set `SDB_REHEARSE_REFRESH='simbad'` to add
the slower SIMBAD metadata refresh, or
`SDB_REHEARSE_REFRESH='simbad,gaia_dr3,tycho2,2mass,allwise'` for the fuller
catalog pass. Batch import also uses bulk refresh for catalog adapters that
support it: Gaia DR3 uses source-ID batches, while 2MASS, AllWISE, and Tycho-2
use VizieR multi-position queries. Set
`SDB_REHEARSE_UPDATE_PROVIDERS` to run an additional sample-level update after
import.

Then run the hierarchy rehearsal. It copies the source database before
migration and writes all generated products under the hierarchy rehearsal
directory:

```sh
conda run -n sdf scripts/rehearse-hierarchy-binaries.sh
```

The script fetches CCDM (`I/274`) and WDS (`B/wds`) through VizieR/cache by
default, runs hierarchy matching, writes `hierarchy-report.md` and
`hierarchy-candidates.csv`, and generates review HTML files for high-candidate
and high-offset identifier-only targets. Pass a second argument to import a
local CCDM file instead of fetching, pass a fourth argument to import a local
WDS file, or set `SDB_REHEARSE_SKIP_WDS=1` for a CCDM-only run. Set
`SDB_REHEARSE_CACHE_DATABASE` to reuse a shared snapshot cache. WDS uses a 30
arcsec rehearsal radius by default; override with `SDB_REHEARSE_WDS_RADIUS`.
The rehearsal is intentionally broad and meant for manual review, not automatic
acceptance, and is not part of the unit test suite.

Live service parsing checks are marked separately from normal tests:

```sh
conda run -n sdf pytest -m live
```

Use these after changing Astroquery/SIMBAD/VizieR query code or mirror
configuration. The tests use `SDB_SIMBAD_SERVER` when explicitly set,
otherwise `mirrors.simbad` from normal SDB configuration, and finally
Astroquery's default when neither is present. The selected hostname is printed
with captured test output. For example:

```sh
SDB_SIMBAD_SERVER=simbad.cfa.harvard.edu \
  conda run -n sdf pytest -m live -s
```

Routine checks should continue to use `pytest -m 'not live'`.

## Reference snapshots and curated data

`sdb` currently uses two rebuildable non-authoritative snapshot databases:

- `sdb-cache.sqlite` is the generic provider snapshot cache. It stores
  provider-returned tables with minimal interpretation and is checked before
  large VizieR/CDS fetches such as WDS/CCDM and reference snapshots.
- `sdb-reference.sqlite` is the reference/application database. It stores
  indexed rows, aliases, coordinates, catalog relationships, and application
  status needed for local photometry/reference matching.

Every stored snapshot also writes an operator-readable companion directory
beside its SQLite database: for example,
`sdb-cache.sqlite.catalogs/vizier/I_276/` contains the upstream `ReadMe` and a
`manifest.json` listing the source URL, checksum, and downloaded tables.
ReadMes remain stored in SQLite as well. Inspect the companion copy when
deciding which tables are scientifically eligible; auxiliary or suspect
tables may be retained in the snapshot without being used for matching or
photometry.
Opening an older cache/reference database recreates a missing companion
directory from the retained database metadata, without another network fetch.

Reference and hierarchy fetches use `sdb-cache.sqlite` by default, then derive
their own interpreted tables from the cached provider snapshot. Pass
`--refresh-cache` to force a new provider download, or `--no-cache` to bypass
the generic cache for a one-off direct fetch.

Ensure the configured snapshots are present and fresh; the default provider
list is `["all"]`, and only missing or older-than-configured snapshots are
fetched:

```sh
sdb reference ensure
sdb reference ensure --check
sdb reference ensure hip2 tdsc
sdb reference ensure --max-age-days 90
```

Use `fetch` when deliberately forcing or diagnosing one provider:

```sh
sdb reference fetch hip2
sdb reference fetch hip2 --refresh-cache
sdb reference fetch hip2 --no-cache
sdb reference status iras_psc
sdb reference apply iras_psc --all
```

Inspect the generic raw-provider cache without opening SQLite manually:

```sh
sdb cache status
sdb cache status --all
sdb cache tables V/70A
sdb cache readme V/70A
sdb cache validate V/70A
```

Use `--provider` with `cache tables` or `cache readme` only if the same catalog
ID has current snapshots from more than one provider. `cache validate` is
read-only and exits non-zero if required cache metadata, table rows, or column
metadata are missing. If a matching reference snapshot exists in
`--reference-database`, the validation report includes the interpreted
reference row count for comparison.

Import a new source-controlled curated revision and review unresolved rows:

```sh
sdb dataset import submm_obs cat/submm_obs.txt
sdb dataset status submm_obs
sdb dataset review submm_obs
sdb dataset reconcile submm_obs
```

## Samples and exports

Samples are many-to-many target groupings and do not change identity or
photometry:

```sh
sdb sample create nearby-stars --date 2026-07-08 --note 'working sample'
sdb sample add nearby-stars TARGET --reason 'sample definition'
sdb sample readiness nearby-stars
sdb update --sample nearby-stars
sdb export --sample nearby-stars --workers 4 --output-dir exports
```

Readiness returns exit status 1 for blockers. Genuine provider no-matches are
completed checks; exclusions, blends, upper limits, privacy, and dirty exports
are review warnings.

For one target or all active targets:

```sh
sdb export TARGET --output-dir exports
sdb export --all --output-dir exports
sdb dirty
```

A successful complete export clears that target's pending export events.
Exports use four worker processes by default. Reduce
`--workers` if the SQLite database is on a filesystem with poor concurrent
locking.

## Remote catalogue access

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


## ALMA cache

ALMA metadata is ancillary and is never fetched while rendering an `sdf` page.
The initial archive load is resumable; routine maintenance is incremental:

```sh
sdb alma status
sdb alma sync --incremental
sdb alma projects TARGET --radius 10
```

If a bootstrap is required:

```sh
sdb alma sync --bootstrap --start-year 2011 --chunk-months 3
sdb alma sync --resume RUN_ID --timeout 300
```

The ALMA cache is rebuildable, but because it shares the main database its
tables are included automatically in a main-database backup.

## Backup, restore, and upgrade

The normal backup command uses SQLite's online backup API, so the live
WAL-mode database does not need to be stopped. It checks the copied database,
records SHA-256 hashes in a manifest, publishes the completed snapshot
atomically, and removes old snapshots only after a new one succeeds:

```sh
sdb backup /backup/sdb --keep 14
```

Additional authoritative local state can be included in the same snapshot:

```sh
sdb backup /backup/sdb --keep 14 \
  --include assets=/srv/sdb/assets \
  --include config=/srv/sdb/sdb.toml
```

Additional live SQLite state must use `--include-database`, rather than a raw
file include, so WAL contents are captured consistently and the snapshot is
integrity-checked. The deployed website uses this for persistent fitting
customisations and job state:

```sh
sdb backup /backup/sdb --keep 14 \
  --include-database sdf-operator=/srv/sdb/export/sdf-operator.sqlite
```

Use `--include-reference` and `--include-cache` when avoiding downloads is
worth their storage cost. These databases are rebuildable and do not need to
be in every daily backup. The minimum irreplaceable set is the main database,
the configured `assets.root` (currently reduced spectra), private deployment
credentials/configuration, and any curated files that are not in version
control. The export tree is regenerable, but retaining it separately can save
substantial refitting time. Its `sdf-operator.sqlite` database is an exception:
it contains persistent fit customisations and must be included in the daily
database snapshot.

There are three useful levels of protection:

1. Daily local snapshots give fast recovery from database corruption or an
   operator mistake. The server deployment runs this automatically and keeps
   14 successful snapshots.
2. Put the snapshot directory on another disk, or copy it off-machine with an
   encrypted incremental tool such as restic or borg. This protects against
   loss of the server disk or machine. A local snapshot on the same disk is
   not a complete backup.
3. Optionally back up the large export tree less frequently or with an
   incremental/deduplicating tool. It contains expensive fit results, but it
   is not authoritative input data.

Test a main-database backup before relying on it:

```sh
sqlite3 /backup/sdb/TIMESTAMP/sdb.sqlite 'PRAGMA integrity_check;'
SDB_DATABASE=/backup/sdb/TIMESTAMP/sdb.sqlite sdb status TARGET
```

To restore, stop writers, copy or online-backup the verified files to their
configured paths, then run `sdb init` to apply any newer migrations. Restore
`sdf-operator.sqlite` to the export root before starting the fitting service.
Never copy only a `-wal` or `-shm` sidecar. Restore `extras/assets` to
`assets.root` when the snapshot contains spectral assets. Deployment secrets
should retain owner-only permissions.

## Troubleshooting

- Provider outage or timeout: inspect the recorded status, then use
  `sdb retry RUN_ID --failures transient` for imports or rerun `sdb update` for
  targets without a current result.
- Interrupted import: use `sdb resume RUN_ID`; do not create a replacement run.
- Interrupted ALMA sync: find the run with `sdb alma status`, then use
  `sdb alma sync --resume RUN_ID`.
- Ambiguous association: use the appropriate `review` command and record an
  override with an actor and reason.
- Missing reference snapshot: run the exact `sdb reference fetch ADAPTER`
  command reported by update.
- Stale output: inspect `sdb dirty`, then run `sdb export TARGET`, `--sample`,
  or `--all` against the canonical output root.
- Suspected database damage: stop writes, preserve the files, and run
  `sqlite3 DATABASE 'PRAGMA integrity_check;'` on a copy.

## Release check

From a clean checkout in the installed environment, run:

```sh
scripts/release-check.sh
```

This runs the deterministic test suite, creates and migrates fresh main and
reference databases, performs an offline add and export, and checks SQLite
integrity. Live provider tests and large snapshot downloads remain separate
deliberate checks.

## Implementation and provenance notes

The following details were retained from the Python port's development
README. They complement the task-oriented instructions above with matching,
storage, provenance, and catalog-policy behavior.

Use `--offline` to disable remote provider queries. Coordinate-defined targets
can be added even when neither service returns a match. Provider outcomes,
candidate scores, astrometric provenance, and manual overrides remain directly
inspectable in SQLite. See `plan.md` for the staged port plan.

`sdb update TARGET` fills absent current provider results without repeating
completed work. Remote SIMBAD, Gaia DR3, Tycho-2, 2MASS, and AllWISE stages are
queried per target; downloaded reference snapshots are matched locally. Missing
snapshots are reported with the required `reference fetch` command and are not
downloaded implicitly. `update --all` applies each snapshot in bulk and runs
remote work with bounded concurrency. Re-running the same command resumes
partial work: current successes and no-matches are skipped, while providers
without a current result are attempted again. Use `--force` for deliberate
refreshes, or `--providers` for a comma-separated subset.

Every export-affecting change appends a unified dirty event for its target.
`dirty` lists targets whose IPAC products may be stale; it does not imply that
their database state is invalid. A successful `export` or an
external `dataset mark-exported` clears all pending events for that target.
Catalog refreshes compare their selected rows, normalized measurements, and
attributes with the previous current result, so a forced but identical refresh
does not create needless export work.

The 2MASS adapter queries the VizieR copy of the authoritative PSC by default;
IRSA remains an explicit fallback backend. Every refresh retains its
target-specific raw candidate rows and status, while only the selected
detection is normalized into `sdf` bands. Provider detections are
canonical within `(provider, release, detection key)`: if two nearby targets
encounter the same AllWISE or 2MASS source, `sdb` stores one set of flux
measurements and two query encounters rather than copying the flux. Previous
refreshes remain available for audit, and current-target photometry is resolved
through accepted rows in the current successful run. Catalog photometry is
stored independently from SIMBAD metadata and user annotations.

2MASS retrieval propagates trusted astrometry to the survey midpoint at epoch
1999.33 and enlarges the initial cone by 1.92 years of target motion, covering
the June 1997 to March 2001 observing window. Returned candidates are then
scored against the target propagated to each row's actual observation date.
This positional route does not require a SIMBAD 2MASS identifier.

When submitted coordinates lack proper motion but a supplied name resolves to
a consistent SIMBAD position with proper motion, the coordinates remain in the
submission record while the richer SIMBAD astrometry is used for epoch-aware
matching. Gaia DR3 still supersedes SIMBAD when confidently matched. The 2MASS
and AllWISE adapters explicitly declare the SIMBAD identifier forms they can
use as corroborating evidence; candidate provenance records the expected IDs,
whether they agree, and whether the association was positional-only or
position-plus-identifier.

VizieR catalogs share one cone-query framework for coordinate construction,
timeouts, provider errors, identifier and coordinate validation, masked-row
handling, raw payload conversion, and band column definitions. Individual
adapter modules contain only release metadata and catalog-specific epoch,
quality, exclusion, and band-mapping rules.

Static TDSC and V/70A snapshots may use existing SIMBAD identifiers as
catalog-specific corroborating evidence when historical coordinates are stale.
The matched identifiers and method are stored in candidate provenance. TDSC
weights component-specific HD/TYC evidence above HIP, because a HIP identifier
can be shared by multiple component rows. V/70A additionally indexes `NN` and
`Wo` names under their corresponding `GJ` designation while preserving the
provider-native name.

Snapshot definitions construct fully qualified catalog identifiers separately
from their stable row keys. Simple identifiers use a prefixed provider column
(for example `HIP 36948`); compound identifiers join declared columns (for
example `TYC 7109-2638-1`). Assignment proposals reuse those declarations
rather than comparing an internal row key with a SIMBAD alias. A combined
`sdb update` refreshes SIMBAD metadata before applying snapshot catalogs so
those aliases are also available to the initial catalog association.

SIMBAD metadata refreshes retain main identifiers, spectral types, current
object-type definitions, parallax and radial-velocity bibliography, and direct
parent/child links. Metadata history and raw responses remain available for
audit. User notes are append-only records in a separate table and are never
modified by remote refreshes.

The versioned astrometric solution used for identity and propagation separately
retains SIMBAD bibliography for coordinates, proper motion, parallax, and
radial velocity. These references remain attached to the solution even when a
later metadata refresh changes other SIMBAD fields, and `sdb status` exposes
the canonical solution's provenance.

For named sources, a SIMBAD solution with useful proper motion remains
canonical when it is positionally consistent with submitted coordinates. Gaia
catalog matches enrich identity and photometry but do not silently replace that
solution. The stored bibliography makes it explicit when SIMBAD's selected
position, PM, or parallax already comes from Gaia and when another measurement
source was used.

Batch import accepts CSV or TSV files with a `name` column, `ra` and `dec`
columns, or explicit `ra_deg` and `dec_deg`
columns; `epoch` is optional and all extra columns are retained. Each input row
has durable identity, SIMBAD, and 2MASS jobs with independent attempts and
errors. Interrupted `running` jobs are recovered on resume, completed work is
not repeated, and transient failures can be reset selectively. Remote requests
run concurrently with per-stage limits but never hold SQLite write locks.

AllWISE refreshes query VizieR by default, with IRSA available as an explicit
fallback. They propagate trusted target astrometry to epoch 2010.5 and search
a cone enlarged by half a year of target motion, covering the roughly year-long
2010 observing interval. AllWISE's own short-baseline proper motion
is retained as raw provenance but is not used for association. W1-W4 are
normalized using the legacy `sdf` bands and quality rules. Manual include/exclude
overrides are append-only, survive later catalog refreshes, and take precedence
during IPAC export. Measurements retain per-band major/minor resolution, its
definition, and provenance. If one current provider source is assigned to more
than one target, both assignments are marked shared and component exports are
excluded by default with an explanatory note. Proximity alone does not exclude
photometry; provider confusion flags are retained for review.

Gaia DR3 photometry refreshes use the Gaia source identifier already selected
during identity resolution, or an independently supplied SIMBAD Gaia DR3
identifier. They do not repeat positional source selection. Native `G`, `BP`,
and `RP` magnitudes are normalized as `GAIA.G`, `GAIA.BP`, and `GAIA.RP`;
mean fluxes, flux errors, observation counts, BP/RP excess, contamination, and
blend counts remain in raw provenance and measurement notes. Contamination and
blend counts are flagged without automatically excluding the measurement.

Hipparcos new-reduction (`I/311`) and TDSC (`I/276`) are complete local
snapshots. Hipparcos contributes only native `HP`; its catalog colors are not
converted or exported as passband measurements. TDSC matches both its main and
supplement tables and contributes component-level native `BT` and `VT`.
Photometry flags indicating that `VTmag` actually contains `Hp` are respected,
so those values are not mislabeled as `VT`. Both snapshots use direct CDS bulk
files rather than synchronous full-table VizieR responses. Tycho-2 (`I/259`)
remains a targeted VizieR query because of its 2.5-million-row main table. When a current,
non-excluded TDSC component supplies a band, the corresponding Tycho-2 row is
retained but excluded from export as an alternate; bands absent from TDSC
continue to use Tycho-2. `sdb` queries the main table and `suppl_1`; supplement
fields flagged as Hipparcos `Hp` are never exported as `VT`. `suppl_2` may be
retained in a complete downloaded snapshot, but is never queried or used:
the I/259 ReadMe describes those 1,146 Tycho-1 entries as probably false or
heavily disturbed.

Canonical detections retain structured service/catalog/table provenance plus
the provider-native identifier column and value when a row can be addressed
that way. Local TDSC detections therefore remain distinct as
`I/276/catalog` or `I/276/supplem`, and source names in the review UI link
directly to a row-filtered VizieR view. Gaia detections and their operator-facing
links both use the VizieR `I/355/gaiadr3` table. The VizieR page links onward to
its ReadMe, so the review UI does not repeat that link. Photometry-matrix rows
group by canonical detection ID rather than by display source ID, so different
native detections cannot be silently merged merely because their labels
coincide.
Catalog coverage treats an older detection with no provenance row as a local
normalization gap. Completing that gap reconstructs snapshot table identity
from the reference database and does not repeat the provider query.

The source-controlled `cat/submm_obs.txt` table imports as an atomic, hashed
dataset revision. Stable `record_no` values identify additions, changes, and
removals. Exact known aliases are materialized through the normal catalog
photometry path; unknown identifiers remain in a review queue. Reconciliation
after adding targets or aliases makes newly associated measurements immediately
available to normal IPAC exports. A durable dirty-target view records which
cached exports need regeneration. Manual associations and record-specific
include/exclude decisions are append-only and survive later file revisions.
Successful `sdb export` calls clear pending-export entries for that target;
`mark-exported` supports exports produced by another process.

`sdb maintenance compare-export LEGACY CURRENT` writes a neutral JSON semantic comparison
of two IPAC exports. It reports metadata, band rows, values, limits, and
exclusions that changed, but leaves every difference unreviewed rather than
treating the legacy export as authoritative.

Whole-catalog VizieR snapshots live in a separate reference SQLite database.
The Gaspar et al. (`J/ApJ/768/25`) adapter downloads both tables once, retains
the complete ReadMe and column schema, and explicitly records the
`table2.r_Age` to `refs.Ref` relationship. Target refreshes then run locally,
copy the selected provider row and resolved age-reference bibliography into
the main `sdb` provenance, and normalize the legacy-compatible `MIPS70`
measurement. Set `SDB_REFERENCE_DATABASE` to avoid repeating
`--reference-database`.

The `ubvmeans` (`II/168`), `paunzen15` (`J/A+A/580/A23`), and `koen10`
(`J/MNRAS/403/1949`) adapters retain complete VizieR snapshots and normalize
the established `sdf`-native optical bands and colours. II/168 component code
`1`, `2`, ... is decoded as the ordinal component `A`, `B`, ... and must agree
with an explicit system-member label plus an identifier or close position.
`D` is stored as system-level combined light from an unspecified subset of at
least two components. It is assigned to A+B automatically only when an exact
composite identifier selects a unique, explicit simple binary; systems with
additional or unclear components remain scope-only review cases. `S` is a
supplementary-identification flag rather than a component and remains
ambiguous for review. These provider-native meanings are independent of which
target query first encountered the row. Paunzen's 0.8 arcsec value is stored
as a catalogue spatial-resolution limit, while Koen's 30 arcsec value is
explicitly a photometric aperture diameter. Koen's SAAO JHKL table remains in
the provider-native snapshot but is not mislabeled as another infrared system.

TDSC (`I/276`) treats `TDSC + m_TDSC` as the native component identity. The
component code uses the WDS designation where possible and otherwise normally
uses A, B, ... in decreasing `VT` brightness. Unsuffixed HD, HIP, and WDS
identifiers remain useful for finding the multiple system, but do not outweigh
a component-specific TYC or suffixed HD/WDS identifier when associating the
photometry. Review items, selected-point details, and matrix rows display the
decoded component. Several TDSC rows for one `sdb` system are therefore normally
distinct component detections rather than duplicate photometry.

`reference apply gaspar13 --all` loads the snapshot once and matches it against
all targets without per-target network or VizieR queries. Application runs
record target outcomes and matched, ambiguous, and unmatched provider rows.
Reapplying an unchanged snapshot processes only newly added targets; after a
snapshot update, only targets connected to added, changed, or removed rows are
refreshed. Use `--force` to rebuild every target deliberately. Affected targets
remain in `reference pending` until a successful normal export clears them.

Snapshot catalogs are registered through shared definitions for acquisition
mode, provider tables, stable compound row keys, identifiers, coordinates,
epochs, relationships, matching radius, and bibliography. `V/70A` is the
second registered snapshot and retains all 3,803 Gliese catalog rows using the
unique `Name + Comp` key. Its legacy `VJ`, `BJ_VJ`, `UJ_BJ`, and `RC_IC`
`xmatch` mappings were disabled, so they remain documented in raw provenance
and are not silently added to exports.

IRAS PSC (`II/125`) and FSC (`II/156A`) are complete local snapshots rather
than per-target remote queries. Their native tables, uncertainty ellipses,
flags, and metadata remain in the reference database; selected rows and
normalized `IRAS12`, `IRAS25`, `IRAS60`, and `IRAS100` measurements flow into
the main database. Quality 1 is represented as an upper limit. The stored
30, 30, 60, and 120 arcsec band scales are documented catalog extent limits,
not positional uncertainties. Candidate retrieval uses a conservative circular
indexed bounding box followed by exact spherical filtering. Candidate scores
use the native 1-sigma uncertainty ellipse (`Major`, `Minor`, and `PosAng`) at
epoch 1983.5 rather than the narrow generic catalog score. A sole candidate is
accepted within three sigma; when several candidates are present, the normal
score-margin requirement still applies. Alternate identifiers are held in a
separate indexed reference-alias table and are not promoted into authoritative
target aliases.

Large static IRAS snapshots are acquired from the CDS bulk files rather than
through a long-running VizieR table request. Rows, aliases, stable keys, and
hashes are inserted in batches. Application bookkeeping remains sparse: the
main database records target outcomes and candidate/selected rows, while the
reference database remains authoritative for the hundreds of thousands of
unmatched catalog rows.

When PSC and FSC both represent the same ellipse-supported detection, export
selection is per band: detections beat upper limits, higher IRAS flux quality
wins, and PSC wins a tie. Non-selected rows remain as excluded provenance.
Uncertain PSC/FSC associations remain review items rather than being merged by
simple proximity.

PSC/FSC overlap decisions are stored as versioned `iras_detection_families`
linked to the exact current catalog runs. The combined rotated positional
covariance must be within three sigma for automatic association. Per-band
`iras_band_selections` identify both the exported measurement and retained
alternate; review families create no selections and therefore do not alter
exports.

Use `sdb review iras-families` to list current uncertain families, or add
`--all` for associated-family audit output including source IDs and band
selection decisions. `sdb reference audit-identifiers iras_psc` compares each
current position-selected row with identifiers supplied independently by
SIMBAD. Results distinguish agreement, catalog-only identifiers, and real
conflicts. Add `--all-targets` to report the reverse SIMBAD-only case and
`--problems-only` to omit agreements. Catalogs participate only when their
definition declares a meaningful SIMBAD identifier namespace.

Ambiguous catalog candidates from cone or snapshot providers can be inspected
with `review catalog-matches` and selected manually with
`override-catalog-match`. Overrides are append-only: the prior run and all its
candidates remain available, while a replacement current run records the
selected row and regenerated measurements. The affected target remains pending
for export until a successful `sdb export`.

The review workspace uses a separate action when an already-ingested detection
was discovered by another target query. Select the catalog cross-candidate and
choose **Accept for this target** or **Reject for this target**. This appends an
audited target–detection association; it never edits or copies the discovery
run or raw provider row, and the latest action remains effective after a later
provider refresh. Accepting makes the detection's canonical normalized
measurements available to the target. Contributor and combined-system
photometry attribution then follows that source association by default: an
active physical target contributes its flux, while a composite target supplies
scope and still requires physical contributors. The drawer shows this ordinary
state without requiring another decision. Explicit per-measurement assignments
are retained only for exceptions such as shared composite measurements,
deliberate reassignment, or genuinely different attribution between bands.
Multiple accepted target associations remain unresolved for review.

Target aliases and catalog association identifiers are deliberately separate.
`external_identifiers` contains submitted names, SIMBAD identifiers, and
explicit manual aliases. Successful 2MASS, AllWISE, Gaspar, and V/70A matches
retain their provider IDs in catalog runs, raw rows, and normalized
measurements but never promote them automatically into target aliases.
Coordinate-less catalogs therefore match primarily against the SIMBAD alias
set; exceptional cases require an explicit reviewed association.

Selected catalog rows may contribute typed, versioned attributes without
changing target aliases, canonical astrometry, SIMBAD metadata, or `sdf`
photometry. V/70A records spectral type, parallaxes, radial velocity, proper
motion, position angle, V magnitude, color indices, absolute magnitude, and
Galactic velocity components with units, uncertainties, quality codes,
reference codes, and notes. `sdb attributes` displays these current values
beside comparable current SIMBAD values; conflicts remain visible rather than
being resolved silently.

Catalog implementations live in the `sdb_identity.catalogs.adapters` package.
Shared VizieR mechanics are in `catalogs/adapters/vizier.py`; 2MASS and AllWISE
contain only their catalog-specific rules, while
`catalogs/adapters/reference.py` implements local
snapshot adapters. Reference definitions, storage, and application orchestration
remain separate from adapter execution.

Samples are lightweight named target groups. A target may belong to any number
of samples, and membership does not modify identity or catalog matching. Create
and inspect them with:

```console
sdb sample create nearby-stars --date 2026-07-06 --note "Working selection"
sdb sample add nearby-stars sdbid-v3-... --reason "sample definition"
sdb sample remove nearby-stars sdbid-v3-... --reason "selection revised"
sdb sample list
sdb sample members nearby-stars
```

Membership changes are append-only and always store an actor and reason; routine
changes can use the configured actor and generated contextual reason. Bulk import
accepts CSV or TSV with a `target`, `sdbid`, or `name` column and is atomic:

```console
sdb sample import nearby-stars members.csv --reason "project list"
```

The `samples`, `sample_membership_actions`, `sample_summary`, and
`current_sample_memberships` tables/views are directly browseable in SQLite.
Updates and exports can select current members without altering the sample:

```console
sdb update --sample nearby-stars
sdb update --sample nearby-stars --providers simbad,gaia_dr3,2mass
sdb export --sample nearby-stars --workers 4 --output-dir exports
```

Export is a separate reconciliation step after update. For a sample view it
derives the fitting groups reached by the current sample and writes one
directory named for the `sdb` ID of each group. The directory contains one rawphot file per
physical or combined observation scope. A small `joint-fit.yml` is present
only when an observation receives contributions from differently named
physical models. A sample containing only an AB target can therefore produce
A, B, and AB rawphot files, with the AB-to-A+B relationship represented once in
YAML. The root JSON manifest indexes the packages and records the database
revision, timestamps, relative paths, SHA-256 hashes, failures, and represented
sample views. Each view carries its complete current membership, so a later
single-target refresh cannot accidentally shrink it:

```console
sdb export --sample nearby-stars --workers 4 --output-dir exports
```

Rerunning skips a rawphot file only when its current scientific projection and
on-disk hash match a previous run manifest in the same output root. Freshness is therefore
destination-specific: a run in one output root cannot falsely make a different
root current. Missing, modified, or scientifically stale files are rebuilt,
while other `sdf` products in the package directory are left alone. A partial run
returns a non-zero status, does not replace that package's `joint-fit.yml`, and
retains per-target results in `export_summary` and `export_items`.

The rawphot format and current `sdf` behavior are unchanged. Configure a default
root as `export.root` in `sdb.toml` (or `SDB_EXPORT_ROOT`) to omit
`--output-dir`.

Reduced spectral files live under the separate checksum-backed `assets.root`
(or `SDB_ASSET_ROOT`). Importing a local product copies it there and records
its observation scope and physical contributors:

```console
sdb spectra import cassis.fits 'HD 12345' \
  --provider cassis_irs --release c20 --product-key 14982144:preferred \
  --source-id 14982144 --format cassis-irs --instrument 'Spitzer IRS' \
  --observation-id 14982144 --contributors 'HD 12345'
sdb spectra status 'HD 12345'
```

To migrate the old `spectra` and `spectra_exclude` tables, preview first. The
second positional argument is the old asset root, not the new configured
`assets.root`:

```console
sdb spectra import-legacy databases/sdb_2026-07-01.sql /old/sdb/spectra
```

The JSON report groups repeated ownership rows into one instrument/AOR
product and reports `ready`, `target_unresolved`, `asset_missing`,
`asset_ambiguous`, or `unsupported_instrument` without writing anything. A
shared AOR uses its matched composite target as observation scope and its
matched physical targets as contributors. Resolve exceptional target matches
with a CSV containing `legacy_sdbid,target` columns, preview again, then apply:

```console
sdb spectra import-legacy databases/sdb_2026-07-01.sql /old/sdb/spectra \
  --target-map legacy-spectrum-targets.csv --apply
```

Apply is idempotent by provider, release, and product key. It copies validated
assets into the configured checksum-backed store and preserves the legacy
whole-product exclusions and notes as audited decisions. Missing files and
unresolved targets remain reported rather than being partially imported.

For new discovery, download IRSA's final Spitzer observation log once and
build the local index:

```console
curl -L -o spitzer_obslog.txt \
  https://irsa.ipac.caltech.edu/data/SPITZER/docs/files/spitzer/spitzer_obslog.txt
sdb spectra index-spitzer spitzer_obslog.txt
sdb spectra search-spitzer 'HD 8907' --radius 6
sdb spectra discover-spitzer 'HD 8907' --radius 6
sdb spectra discover-spitzer --sample nearby-stars --radius 6
sdb spectra discover-spitzer --all --radius 6
```

The index contains positioned IRS staring AORs only. Search propagates the
target to each observation date and returns separation, AOR, program, label,
and an SHA link. `search-spitzer` is read-only; `discover-spitzer` retains the
query and candidate encounters. Neither creates a canonical spectral product:
that waits until a real CASSIS reduction can be acquired and validated. A
later or earlier CASSIS import with the same AOR is linked automatically, so
the result is import-order independent. Candidate observations without assets
remain visible in the review Spectra dialog but are not export/readiness
blockers. Re-indexing is idempotent; importing a newly named release makes the
older release inactive while retaining its provenance.

`discover-spitzer` accepts exactly one of `TARGET`, `--sample`, or `--all`.
One-target output includes the matching AORs. Sample/all output is deliberately
compact and reports target, match, candidate, and linked-product counts; add
`--details` to emit every retained candidate. The batch path loads the active
index state and target astrometry together and performs one transaction. On the
1,037-target scale rehearsal it took 2.7 seconds after indexing, finding 168
AOR encounters around 136 targets. The initial equivalent implementation took
9.6 seconds; the retained exact candidate check is unchanged.

Ordinarily one product-level decision applies to every reader segment.
`sdb spectra include|exclude PRODUCT_ID --segment SL1` records an exceptional
module-level eligibility override, and `inherit-segment` restores the product
defaults. Exported packages with eligible spectra gain `spectra.yml` and a
`spectra/` directory; paths are package-relative and checksums are verified.

Use `sdb photometry fitting-groups --view readiness TARGET|--sample NAME|--all`
after applying assignment proposals. It groups scope blockers at target/system level and
separates confirmed composite targets missing contributors from targets whose
physical/composite role has not yet been decided. Table output is the default;
JSON and JSONL retain provider/band counts, imported system members, and the
read-only immediate SIMBAD-relative preview.

An initial local assignment UI is available with the optional review
dependencies:

```console
pip install -e '.[review]'
sdb review serve --sample nearby-stars --open
```

### Mounting review beside the `sdf` catalog

The review application can remain loopback-only while a reverse proxy exposes
it below a path such as `/review`. Configure the public mount path so generated
links and browser API requests do not collide with `sdf`'s `/target` and `/system`
routes:

```shell
sdb review serve --all \
  --host 127.0.0.1 --port 8782 \
  --base-path /review \
  --sdf-base-url '' \
  --auth-user-header X-SDF-User \
  --auth-session-secret-file /srv/sdb/session-secret \
  --auth-login-url /auth/login
```

The `sdf` catalog and `sdb` review application must read the same stable secret.
The reverse proxy removes client-supplied `X-SDF-User`, authenticates only the
`/auth/login` handoff, and sets the header from that identity. The signed
session then works in both applications. Every review route requires an active
`sdb` user with the administrator role, browser mutations require the page's
CSRF token, and the authenticated username is recorded as the actor regardless
of submitted form data. `--sdf-base-url` enables links from review targets to
`/system/...` and `/admin/system/...`; use an empty value when `sdf` shares the
same origin.

The review queue defaults to **Needs a decision**: possible duplicates,
fit scope or ownership blockers, spectral reviews, and catalog ambiguities
that affect a provider already supplying fit photometry. Use **Other catalog
ambiguities**, **Coverage gaps**, or **All flagged** for broader triage.
The Sample filter on an all-target server narrows the same queue to current
members of one sample.

The queue builds in the background. On first use the page shows progress
and opens the queue when it is ready. Later refreshes keep the last complete
list visible; reload when the updated queue is ready. Direct target links
work even before the first build completes.

It provides a live readiness queue and embeds the existing Plotly sky/system
review. Selecting a plotted catalog source opens the assignment editor for its
canonical multi-band detection. Changes are previewed before an audited atomic
apply; current assignments and provider exclusions remain visible, and the
server is restricted to localhost. See `docs/operations.md` for current scope
and limitations.

Target role is a modelling decision rather than a multiplicity claim:
`physical` creates one fitted model node (including a deliberate unresolved
combined-light approximation), whereas `composite` is a measurement-only scope
whose photometry requires separately represented physical contributors.

Multi-target updates use an adapter's optional `query_many()` path automatically.
Gaia DR3 performs bounded concurrent VizieR lookups for the established source
IDs. VizieR-style cone adapters use bounded concurrency or multi-position cone
queries, so 2MASS, Tycho-2, and similar providers can refresh several targets at
once while retaining the normal per-target query and matching behavior.
Returned rows still pass through the same per-target scoring, raw-row storage,
normalization, ambiguity, dirty-export, and provenance code as an interactive
refresh. Configure request size with `--chunk-size`:

```console
sdb update --sample nearby-stars --providers gaia_dr3,2mass,tycho2 --chunk-size 500
sdb update --all --providers gaia_dr3,2mass,tycho2 --chunk-size 1000
```

Each attempted chunk is recorded in `catalog_batch_requests` and summarized by
`catalog_batch_status`. A failed bulk request falls back to the adapter's
ordinary per-target query and links those catalog runs to the failed request.
Adapters without `query_many()` continue to use ordinary individual queries.

Before delivering a sample, inspect its readiness without making network
requests or changing database state:

```console
sdb sample readiness nearby-stars
sdb sample readiness nearby-stars --providers simbad,gaia_dr3,2mass,allwise
```

The JSON report lists per-target missing, ambiguous, and failed provider
results; unresolved IRAS families; excluded, shared, blended, upper-limit, and
private photometry; pending exports; and an incomplete latest sample export.
It also reports the global unresolved curated-record count as context because
unassociated records cannot reliably be assigned to a sample. A genuine
provider `no_match` is complete rather than an error. The command exits with
status 1 only for blockers; review-only warnings such as pending export changes
retain status 0.

ALMA archive metadata is cached as ancillary data in the main SQLite database;
it is never fetched during `sdf` page rendering and does not alter photometry or
sample membership. Bootstrap the complete ObsCore archive in yearly chunks:

```console
sdb alma sync --bootstrap --start-year 2011 --chunk-months 3
```

The bootstrap uses durable, resumable calendar-quarter TAP jobs by default,
with bounded polling and automatic archive-mirror failover. It includes rows
without `t_min`, stores public and proprietary metadata (`public=None`
semantics), and reconciles rows absent from a later full bootstrap. Subsequent
updates use the archive's `lastModified` watermark so
old observations that are released, corrected, or reprocessed are not missed:

```console
sdb alma sync --incremental
sdb alma sync --resume RUN_ID --timeout 300
sdb alma status
sdb alma projects sdbid-v3-... --radius 10
```

The live archive returned 818,762 product rows, mostly repeated spectral-window
and product metadata. Synchronization folds them directly into 31,239
proposal-qualified member OUS rows; no product-row cache or later compaction
step is retained.
Each member retains merged target names, observing interval, release date,
rights, `band_list`, `lastModified`, and all distinct sky pointings/footprints.
Two early-science member UIDs were reused by different proposals, so the stable
key is `proposal_id + member_ous_uid`, not the member UID alone.

Spatial coverage remains exact through a separate deduplicated index of 177,807
member pointings; this is not a second metadata copy. Project lookup propagates
target proper motion to each member midpoint and returns distinct project codes
with member counts and bands. Warm lookup against the complete cache is about
0.12 seconds. `alma_archive_status`, `alma_sync_chunk_status`, and
`current_alma_projects` are browseable views.
The live `sdf` integration should replace its legacy `alma_obslog` query only
after deployment supplies the new SQLite database path explicitly.
