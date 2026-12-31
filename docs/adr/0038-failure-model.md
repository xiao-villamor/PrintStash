# Run Obico's detection model without shipping it

Failure alerts first needed an Obico ML server beside PrintStash. Few people run one. An installation can now download only the weights of the same model and look at the photos itself.

## Download the weights, ship nothing

Obico publishes the weights under AGPL-3.0. PrintStash uses the Elastic License 2.0, so it does not include, mirror or modify them. The administrator asks for the file, and the installation fetches it from Obico's own release page. The offer names the author and the license and links to that page.

The code that prepares a photo and reads the answer is ours, written from the inputs and outputs the file declares. Nothing comes from Obico's server.

The file does not say how a photo must be shrunk, or when two boxes are one failure. A plain guess agreed on clear failures and drifted on doubtful photos. So the same photos went through Obico's official server, treated as a closed box, and through ours, and we kept the settings whose answers matched:

- Shrink by sampling between the four nearest pixels. Averaging every pixel, the usual way to shrink a photo well, hides thin threads from the model.
- Ignore boxes below 0.08, and treat boxes that overlap by 0.45 or more as one failure.
- Do not turn a photo by its EXIF orientation.

Repeat that comparison before changing any of them, or when Obico publishes new weights. It needs the weights and Obico's server, so it is not part of the test suite. The tests hold the settings instead.

One exact release is accepted, by size and SHA-256. A new version of the weights is a change in [the release](../../backend/app/modules/printing/failure_alerts/model/release.py), with a new measurement of what it finds.

## Give the model its own process

The model runs in [a child process](../../backend/app/modules/printing/failure_alerts/model/process.py) with a fixed memory ceiling and low priority. It does not share the memory pool of the search models: a long search job must not leave a print unwatched, and a watched print must not delay search. One process serves every printer, because a photo takes less time than the pause between two of them. It leaves when no photo arrives for a minute.

A crash, a hang or a lack of memory costs one photo. The next photo starts a new process, and the settings say what went wrong.

## Keep one detector

The model and a server are two kinds of the same single row. Two detectors would need a rule for when they disagree, and nobody asked for one. The model becomes the detector only after the file is verified and has answered a test photo, so a failed download leaves the previous server working.

## Turn on watching for cameras nobody decided about

Installing a detector that then watches nothing would look broken. Installation turns the switch on for printers with an enabled camera whose switch was never touched. A choice someone made is never changed.
