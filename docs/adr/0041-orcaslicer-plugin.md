# Save exports from inside OrcaSlicer

OrcaSlicer 2.5 runs Python plugins that can add a tab and see every exported file. The earlier upload script had to be configured in each process preset, with a key in plain text, and lost the export when the server was off. The [plugin](../../integrations/orcaslicer/printstash/__init__.py) replaces both.

## Release one file name

Orca knows a local plugin by the name of its file. A wheel with its version in the name would install beside the older one, with a second tab and without the connection. Every release therefore attaches `PrintStash.whl`. Orca keeps the settings when the file is replaced, but forgets the permissions, so the plugin asks for the server again when its tab is added.

The Plugin Hub of Orca Cloud is the other way to install it. Orca offers an update there when the published version is higher than the installed one, so the release tag is the version of both and `pyproject.toml` holds none. A release that did not change the plugin is not published: updating makes Orca ask for its permissions again, for nothing. GitHub signs each publication, so no key is stored. The address of the plugin on Orca Cloud is the repository variable `ORCACLOUD_PUBLISH_URL`, and without it only the release file is made.

A plugin from the Hub is named after its identifier there. Orca therefore treats it as another plugin than `PrintStash.whl`, with its own settings: whoever changes from one to the other connects again and removes the first.

## Keep a limited key

The password makes one key that can read the library and add files. Orca stores plugin settings as plain text, so nothing stronger is stored: not the password, and not a browser session.

On Linux each Orca window keeps its cookies in memory and forgets them when it closes. Showing PrintStash there would ask for a sign-in every time, and a stored session would solve it by keeping full access on disk. The plugin opens the user's browser instead. Orca asks once for each address. The browser starts without Orca's own `LD_LIBRARY_PATH`, whose libraries would break it. On Windows and macOS Orca's window remembers the session.

Orca adds its own styles to every page in such a window, which change the buttons and colors of PrintStash. The [page bootstrap](../../frontend/public/theme-bootstrap.js) removes those two style elements by their identifiers.

## Copy first, send later

The slicing step runs inside Orca's export. An exception there cancels the export, and waiting for the network would delay it. The step only copies the file and always returns a result. One background thread sends the copies, waits longer after each failure and deletes a copy when PrintStash has saved it. Problems that waiting cannot solve stay in the list until the user decides.

Orca's permission check raises `PermissionError` without an error number, and only the window thread can show its question. That is how the plugin tells a denied permission from a refused connection.

## Know a part by its path

Orca remembers where each part was loaded from, and a plugin can attach nothing else to it. Files from the library are therefore kept in folders named after the server and the file's id. The path answers which Model a part belongs to, and the upload says so. File names decide only for parts that came from elsewhere.

A part of a kept project has the project's path, whose folder names the Revision. The server accepts a Revision as the origin of a part for that reason. Renaming a part or changing its mesh keeps the path, and so the Model.

A plugin cannot add a part to the plate. Starting Orca again with the file hands it to the window that is open. Several windows are allowed by default, so the command ends with `-- --single-instance`: Orca looks for that word in the whole command, but its option parser refuses it anywhere before `--`. No documentation promises this. If a version stops honouring it, a second window opens; the plugin notices that the process did not end and says which preference to change. On macOS the system hands the file over. Orca asks once for each command, which includes the file. A fixed command would need a fixed path, and the path is the identity. The user can give full access instead; the plugin does not look for a way around the question.

## Show history where the decision is made

The settings that worked matter before slicing, so they are in a panel beside the plate and not only in the tab. The server answers for the whole plate at once with a fixed number of queries and a bounded number of Revisions. The panel opens with OrcaSlicer and also searches the library, because going to the tab for each part means leaving the plate. Closing it is an answer: it stays closed until the user turns it on.

Print counts stay with administrators, as everywhere else. The key of the plugin cannot record outcomes, so a new Revision needs a test until somebody judges the print in PrintStash. A status field in Orca would ask for the result before there is one.

## Keep the project with its Revision

The G-code alone cannot be edited. The 3MF project is stored beside it, not as another Artifact: it would appear as a source file, be measured and rendered, and compete for the Model's preview. The first project a Revision receives stays, because the same G-code always comes from that plate.

Only Orca's window thread can write the project, and it stops while it does: about one second for a detailed boat. The plugin asks once, after the export succeeded, when the plate is still the one that was sliced. The project follows the G-code on its own; when it is refused, the export stays saved. For a Bambu Lab print Orca reports the job from another thread. A page of the plugin is asked to send a message, because its answer arrives on the window thread, and the copy is skipped when that takes too long. A slice saved by hand later has no project: nothing says that the plate is still the same.

## Put the step back

Orca runs a slicing step only when the process preset names it, and has no setting for all presets. The plugin adds its step to the preset in use at startup and whenever another one is chosen. The preset then counts as modified, which is the visible cost. The step has its own name, because Orca remembers which capabilities are on by name alone.

For Bambu Lab printers Orca runs the step after slicing, on its temporary file, and not again when the plate is exported. Saving every slice would fill the library with files nobody wanted, so those wait for the user. A print that Orca sends does not say which plate it was. It saves the slice only when a single one is waiting.
