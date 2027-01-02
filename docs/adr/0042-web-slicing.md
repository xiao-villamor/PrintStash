# Slice one plate against an exact source

A Model can acquire a new Design Version while an operator is preparing a
plate. A request identifies the [source Artifact and its bytes](../../backend/app/schemas/slicing.py)
and records the selected machine, nozzle, material, process, effective
settings and object transforms. The UI and MCP submit the same validated
request. The [Job](../../backend/app/modules/slicing/jobs.py) checks the source
and the identity of the installed engine and preset before it accepts a
result. A newer source or a replaced preset requires fresh validation.

## Let the operator install the engine

The application can operate with no engine installed. The [provider](../../backend/app/modules/slicing/provider.py)
accepts a fixed set of actions, validated values and private copies of input
files. An administrator chooses the executable, configuration and approved
profiles on the host. A [separate adapter](../../integrations/orca-engine/README.md)
owns OrcaSlicer flags, inherited settings, transforms, sandbox limits and
output checks. This keeps desktop libraries and engine releases out of the
default installation. Connecting another engine requires it to meet the
same contract, including all refusal paths.

The [registry](../../backend/app/modules/slicing/registry.py) binds each
installation to its adapter and configuration. Identical slicer binaries
can sit behind different trust boundaries. A request accepted for the
desktop must fail if that desktop disappears, even when a server runs the
same version. The editor and MCP send the selected installation digest
before validation, when the engine first needs the mesh. The service
checks it again when it accepts the job. A [companion](../../integrations/orca-companion/README.md)
connects through a private socket so it can go offline without requiring a
permanent service. [Settings](../../backend/app/modules/slicing/policy.py)
can disable provisioned identities. Letting a browser supply an executable
path would give a client control over the server process.

Browser slicing has one additional boundary. A worker can render a useful
toolpath without installing native libraries on the server, but a client can
also submit an unrelated file. The server verifies the runtime identity and
[measures the plate](../../backend/app/modules/slicing/browser_geometry.py)
independently. The submitted bytes stay in a private staging lease. A durable
Job checks the approved settings, allowed motion, deposited layers and
[estimates](../../backend/app/modules/slicing/browser_output.py) against those
bytes before releasing a preview. The digest makes a retried delivery
identifiable. Neither a digest nor those checks prove shape equivalence.
The browser origin and the need for review stay visible. A sessionless MCP
caller can prepare that configuration and hand it to the editor.

The operator supplies the runtime separately. The dependency checker tracks
its pinned, same-origin worker URL in the slicing client. A relative workspace
URL would ask Vite to bundle the runtime into every installation.

## Check calibration and changes of filament

A nozzle can legitimately leave the bed during a purge. Treating every
move before a layer marker as trusted would grant an uploaded program the
same exception. For browser programs, the [motion verifier](../../backend/app/modules/slicing/browser_motion.py)
marks normalized calibration fields with a byte excluded by the input
grammar and checks the values separately. The pinned M1 preset has a raised
front recess. Low travel past it needs a separating axis between the entire
segment and the recess hull. Contact or an ambiguous intersection fails the
[clearance check](../../backend/tests/unit/modules/slicing/test_browser_output.py).

The [X1 Carbon adapter](../../integrations/orca-engine/orca_engine/changes.py)
recognizes only complete, approved PLA or PETG tool-change sequences and
verifies the variable slots, heights and waypoints separately. The machine
writes heights with six significant figures. Its layer totals round to a
micrometre, so exact string equality would reject valid support interfaces.
[Native checks](../../integrations/orca-engine/smoke/advanced.py) compare the
generated program to the reported assignments.

## Derive parts from one Artifact

A STEP or 3MF file can contain the entire project. Storing only its exported
meshes would lose the link to the original bytes and settings. Passing the
original archive to a slicer would also let its scripts and presets influence
execution. A [bounded importer](../../backend/app/modules/slicing/imports.py)
extracts a manifest, part digests and warnings. Review records that exact
description. Reopening or slicing checks the derived parts again. The
[adapter](../../integrations/orca-engine/orca_engine/project.py) rebuilds the
plate from the selected geometry and the supported edits. A change to the
import result requires fresh review.

## Keep one set of effective settings

A [print goal](../../frontend/src/features/slicing/simple-settings.tsx) edits
three fields on the current plate. All settings views work on the same
values. A local preset stores overrides with the digest of its base profile.
The engine advertises supported layer heights for each nozzle. The browser
narrows the controls to that list
and [validation](../../backend/app/modules/slicing/configuration.py) checks
it again for every plate. Preview and history describe the settings
recorded in the result. A later change to the installed preset cannot
rewrite that description.

A project shares a palette across plates. A slot identifies its color,
approved profile and optional material source. Actual grams per slot drive
inventory costs, so using one price for the whole plate would be misleading.
[Comparison](../../backend/app/modules/slicing/comparison.py) only subtracts
slot weights directly when both results use the same assignments.
Profile names alone cannot prove palette compatibility. The adapter
fingerprints the machine, surface, process and material settings that
must match across a palette and compares those values at execution.
An imported color without a material needs an explicit assignment.

Removing a part can change every subsequent object number. A comparison
uses the source identity and placement to match surviving copies before
matching moved parts from the same source. It reports both numbers when
a part moves in the list.

## Keep the plate and the toolpath together

[Prepare](../../frontend/src/features/slicing/plate.ts) draws only after a
change. The bed has a static texture and the geometry of each source is
shared across copies. A model can have millions of triangles, so dragging
updates a transform once per frame and commits a single edit on release.
The same plate, coordinate origin and viewing direction carry into Preview.
The [pointer tests](../../frontend/src/features/slicing/__tests__/plate-gestures/pointer.test.ts)
cover competing gestures, snapping and cancellation.

In Preview a deep single layer might contain only a few hundred segments
after hundreds of thousands of earlier segments. [Layer selection](../../frontend/src/lib/toolpath-lines.ts)
moves the starting offset of the existing attributes. That keeps parallel
color and geometry data aligned without uploading a second copy, and avoids
processing all the hidden layers on each camera change.

[Auto orient](../../frontend/src/features/slicing/orientation.ts) ranks
candidate bases from a bounded sample. A large flat face may be only two
triangles alongside thousands of small details. Each block keeps its largest
triangle and samples the rest by area. Stepping by the inverse golden ratio
avoids picking the same position in repeated geometry. The full mesh decides
fit. Near a vertical pitch, rounding to a right angle can lift one edge off
the bed. Computing the remaining angles from the horizontal projection
keeps the [selected face level](../../frontend/src/features/slicing/__tests__/orientation.test.ts).

Each request records the layout and settings of all plates so the operator
can [reopen the project](../../frontend/tests/e2e-real/installations/slicing.spec.ts).
Only the selected plate goes to the engine. [Slice all](../../frontend/src/features/slicing/use-plate-jobs.ts)
sequences those same requests. Each accepted Job is durable. Keeping the
remaining intent in the editor prevents a second queue and stops new
submissions on cancellation, validation failure or closing the tab.

A transfer changes two histories
together. The [paired undo](../../frontend/src/features/slicing/plate-edits.ts)
requires both histories to reach the same transfer before either part can
change back. This protects subsequent edits on another plate.

Each plate has one private result. A project with temporary extra STLs
can be reviewed and exported. Keeping it as a Revision would tie the result
to only one of its sources after the temporary files expired.
[Saving an eligible result](../../backend/app/modules/slicing/revisions.py)
attaches it to the original Design Version as an experimental Revision.
[Recommendation](0025-revision-choice.md) and [printing](0003-print-dispatch.md)
remain separate operator actions.
