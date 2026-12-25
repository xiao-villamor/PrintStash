# Show the visual change in the PR

Reviewers should see the result without running the branch. Images illustrate
the change. The coverage matrix still proves it.

| Change | Show |
| --- | --- |
| Layout, color or a new state | PNG before and after, same data, viewport and theme |
| Wording only | The old and new text, quoted. Add a PNG when an existing journey shows it or its length can break the layout |
| Interaction, transition or multi-step flow | GIF of the gesture and its result, 15 seconds at most |
| Theme-dependent styling | Light and dark PNG |
| Nothing visible | "None" and the reason |

Choose one to three images that show what the PR changes. Crop to the relevant
area only when the full screen makes it unreadable.

## Capture

Use the desktop viewport from the [Playwright review
rules](../../create-tests/references/tests/playwright.md#viewport-and-visual-review)
with the navigation sidebar collapsed; the capture command sets both. Record an
existing browser journey with simulated data, from `frontend/`:

```bash
pnpm test:e2e:capture tests/e2e/printers.spec.ts -g "resolve a stale active job"
```

Each test leaves a PNG of its last state and a `video.webm` under
`test-results/capture/`. The next browser run deletes that folder, so copy what
you need to the ignored `.pr-media/` at the repository root, for example as
`before.png`. For the "before" image, run the same journey on the merge base.
If no journey reaches the state, the PR probably lacks a browser test for it.

The command starts its own servers and stops if ports 3210 or 4210 are busy.
Choose others with `PLAYWRIGHT_PORT` and `PLAYWRIGHT_API_PORT`.

Convert the useful seconds, from the repository root. This needs `ffmpeg`:

```bash
python3 scripts/pr_media.py gif <video.webm> .pr-media/queue-release.gif --start 2 --seconds 6
```

Add `--crop width:height:x:y` when empty space makes the text hard to read.

Open every file and read it at full size before publishing. Use synthetic data
only. Discard any capture that shows a real library, user name, address,
printer, token or private report. The tool refuses files under
`reports/`. Published images are public, and deleting the reference does not
reliably remove them.

## Publish

Open the PR first, then publish with its number:

```bash
python3 scripts/pr_media.py publish <pr> .pr-media/before.png .pr-media/queue-release.gif
```

The files go to `refs/pr-media/<pr>`, outside every branch, so they never enter
`main` or an ordinary clone. Paste the printed Markdown under **Visual changes**
and replace each alt text with a sentence describing what the image shows. The
links are pinned to one commit. After a change that alters the screen, capture
and publish again and update the links.

Publishing needs push access. Contributors working from a fork can drag the
files into the PR description on GitHub.
