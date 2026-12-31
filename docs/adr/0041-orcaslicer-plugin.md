# Save exports from inside OrcaSlicer

OrcaSlicer 2.5 runs Python plugins that can add a tab and see every exported file. The earlier upload script had to be configured in each process preset, with a key in plain text, and lost the export when the server was off. The [plugin](../../integrations/orcaslicer/printstash/__init__.py) replaces both.

## Release one file name

Orca knows a local plugin by the name of its file. A wheel with its version in the name would install beside the older one, with a second tab and without the connection. Every release therefore attaches `PrintStash.whl`. Orca keeps the settings when the file is replaced, but forgets the permissions, so the plugin asks for the server again when its tab is added.

## Keep a limited key

The password makes one key that can read the library and add files. Orca stores plugin settings as plain text, so nothing stronger is stored: not the password, and not a browser session.

On Linux each Orca window keeps its cookies in memory and forgets them when it closes. Showing PrintStash there would ask for a sign-in every time, and a stored session would solve it by keeping full access on disk. The plugin opens the user's browser instead. Orca asks once for each address. The browser starts without Orca's own `LD_LIBRARY_PATH`, whose libraries would break it. On Windows and macOS Orca's window remembers the session.

Orca adds its own styles to every page in such a window, which change the buttons and colors of PrintStash. The [page bootstrap](../../frontend/public/theme-bootstrap.js) removes those two style elements by their identifiers.

## Copy first, send later

The slicing step runs inside Orca's export. An exception there cancels the export, and waiting for the network would delay it. The step only copies the file and always returns a result. One background thread sends the copies, waits longer after each failure and deletes a copy when PrintStash has saved it. Problems that waiting cannot solve stay in the list until the user decides.

Orca's permission check raises `PermissionError` without an error number, and only the window thread can show its question. That is how the plugin tells a denied permission from a refused connection.

## Put the step back

Orca runs a slicing step only when the process preset names it, and has no setting for all presets. The plugin adds its step to the preset in use at startup and whenever another one is chosen. The preset then counts as modified, which is the visible cost. The step has its own name, because Orca remembers which capabilities are on by name alone.

For Bambu Lab printers Orca runs the step after slicing, on its temporary file, and not again when the plate is exported. Saving every slice would fill the library with files nobody wanted, so those wait for the user. A print that Orca sends does not say which plate it was. It saves the slice only when a single one is waiting.
