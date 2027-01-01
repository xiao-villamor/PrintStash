PrintStash is a self-hosted library for your models, their G-code and your print history. This plugin puts that library inside OrcaSlicer.

**You need your own PrintStash server**, later than version 0.18.0. It is free to run at home: [install it](https://github.com/xiao-villamor/PrintStash#readme).

## Add a model from your library

Search beside the plate and press Enter. For each model on the plate you see the settings that printed it well before, with your notes.

![Searching the library beside the plate and adding a model](https://raw.githubusercontent.com/xiao-villamor/PrintStash/0791322b1050884e3fba99c9e877baf4261e652e/orca-add-to-plate.gif)

## Every export is saved

Each G-code you export goes to its model, together with the 3MF project, a label and notes. If your server is off, the file waits on your computer and is sent later.

![Exporting a plate and finding it saved in PrintStash](https://raw.githubusercontent.com/xiao-villamor/PrintStash/0791322b1050884e3fba99c9e877baf4261e652e/orca-save-print.gif)

## Good to know

- It needs OrcaSlicer 2.5.1 or later. It was tried on Linux; Windows and macOS have not been tried yet.
- It connects only to the server you enter. Your password is used once, to create a key that can only read the library and add files. OrcaSlicer keeps that key without encryption, and you can revoke it in PrintStash.
- OrcaSlicer asks you to allow the background upload, the connection to your server and each file the plugin opens.
- With Bambu Lab printers a slice is saved when you press **Save**, because OrcaSlicer does not tell plugins about those exports.
- If you installed `PrintStash.whl` by hand before, remove it first and connect again.

[Read the guide](https://github.com/xiao-villamor/PrintStash/blob/main/docs/orcaslicer.md) or [report a problem](https://github.com/xiao-villamor/PrintStash/issues). The source is available under the Elastic License 2.0.
