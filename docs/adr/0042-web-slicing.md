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

## Keep one set of effective settings

A [print goal](../../frontend/src/features/slicing/simple-settings.tsx) edits
three fields on the current plate. Both settings views work on the same
values, including advanced overrides. The engine advertises supported
layer heights for each nozzle. The browser narrows the controls to that list
and [validation](../../backend/app/modules/slicing/configuration.py) checks
it again for every plate. Preview and history describe the settings
recorded in the result. A later change to the installed preset cannot
rewrite that description.

## Keep the plate and the toolpath together

[Prepare](../../frontend/src/features/slicing/plate.ts) draws only after a
change. The bed has a static texture and the geometry of each source is
shared across copies. A model can have millions of triangles, so dragging
updates a transform once per frame and commits a single edit on release.
The same plate, coordinate origin and viewing direction carry into Preview.
The [pointer tests](../../frontend/src/features/slicing/__tests__/plate-gestures/pointer.test.ts)
cover competing gestures, snapping and cancellation.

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
Only the selected plate goes to the engine. A transfer changes two histories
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
