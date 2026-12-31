# Let the label on a printer confirm its bed

Whoever takes a part off a printer is standing at the machine, often with gloves on and a phone that never opened PrintStash. A label that always asked for a sign-in would be skipped, and the queue would wait. The label itself can therefore be the permission.

## Give the label as little as the task needs

A label opens one printer and two actions: how a print came out, and that the bed is clear. It cannot hold, pause, cancel, start or print again. It shows names, pictures and times, and leaves out addresses, error texts, filament and live camera feeds. Every request resolves the [token](../../backend/app/modules/printing/bed_labels.py) first and stays with that printer. A wrong, replaced or removed label gives the same answer.

Confirming names the prints that the person saw. A print that ended since then keeps waiting. A verdict given without an account has no author, and it never replaces an earlier one.

## Let the administrator ask for an account

The token has 128 random bits, so nobody guesses it. Someone with a photo of the label can still confirm a bed that holds a part, and the next print would start on it. In a home that is as likely as somebody pressing the printer's own buttons. In a school or a shared workshop it is not acceptable.

The label therefore says who may use it. With an account it opens only for people who could release that bed in the queue, and records their name. Pictures appear only for models that the account may see in the Library, while an open label shows them to anybody. The name a file had when it was sent appears in both cases, as it does in the queue. The choice belongs to the stored label and not to its address, so changing it needs no new paper. No printer has a label until its administrator creates one, and a new label stops the old one at once.

## Limit the finish photo to the waiting print

A photo can show the room around the printer. Existing and new labels hide it by default. A printer administrator can require camera access for the photo even when the label itself is open. Sharing the photo with everyone who may open the label also requires permission to manage cameras. Each image request checks both choices and serves only the saved finish thumbnail of a print still waiting on this printer. Clearing the bed ends access through the label. Restoring a backup keeps the latest choices for both the label and the photo.

## Keep the token readable

A share link is shown once and stored as a hash. A label gets lost or dirty and has to be printed again without stopping other copies, so the token is also stored encrypted. The hash finds it. Reading it needs the printer's admin role and write scope.

After a [restore](0007-restored-access.md), a label works only if it still worked in the database that was replaced, and for the people it was last open to. If the encryption key is lost, the label goes with it, because nobody could print it again, and the administrator creates a new one.
