# Manufacturing multipart models

This feature shipped in 0.14.0.

Manufacturing is reached from a Multipart Model's **Create build** or **Build
history** links. It is no longer a destination in the general navigation.
Opening **Build history** from a set shows that set’s runs. Clear the filter to
see other sets. Viewers can inspect history. Creating runs requires edit access.
Existing build URLs, saved runs and their results remain available.

Choose **New multipart set** in the library to name a set and select its initial
Models. Browse collection folders or search across the library; selections stay
when changing folders or pages. A folder checkbox selects or deselects its Models,
including subfolders; its counter shows the selection within that folder. A folder
that exceeds the remaining space is left unselected so you can browse into it.
**Select this page** selects the visible Models,
up to 100 per set. The models you picked stay in one row above the list, where
you can remove them. Choose the destination collection separately, then create the
set. It needs a name and at least one Model. Each selected Model starts as one
Part with quantity one, and remains independently reusable. The set and its initial Parts are saved together.

Choose **Collapse sets** in the bar above the collection tree to list a set once
instead of repeating the Models inside it. On a phone the button is in the
collections drawer. The library, the tree and its counts follow the same choice.
A text search still finds each part by name, and a Model appears again when its
set is deleted or is not in the open collection. Choose it again to list every
Model.

## Export a set as one 3MF

Choose **Export 3MF** on a Multipart Model to get one file to slice yourself.
Every piece is a separate object named after its part, at its original size, laid
out on your bed without overlaps. The file holds geometry only: no slicer
settings, supports or colours. Your original files are not changed.

Pick the parts and how many copies of each. A part with several files lets you
choose which one to use. Then pick a printer whose bed size PrintStash knows, or
type the width and depth. The spacing between pieces starts at 4 mm. This browser
remembers the last bed you used.

One export is one bed. Copies that do not fit are named before you export and
left out of the file; lower the quantities, or export them separately. Pieces are
turned by up to 90 degrees to fit, and never tipped over: they keep the
orientation of the file. A part whose size is not known yet is measured during the
export, so the result can leave out more than the preview did.

You can close the dialog while the file is written. The download stays in
**Notifications** for 24 hours, and the ten newest exports of each person are kept.
Exports are not added to the library or to backups.

STL and 3MF files can be exported; a part that has neither says so. From a 3MF file
all its objects are exported together as one piece. Anyone who can see the set can
export the files they can see. One export holds up to 100 parts and 1,000 copies.
The result says how many of the requested pieces are in the file. When it does not
hold the whole set, its name says how many parts and pieces it has.

## Describe a set and create a build

A Multipart Model describes a composition. Give each Part its quantity per
object, then choose **Create build** to record a particular manufacturing run.
Existing parts start at one. A build copies the composition, quantities and Model
Choices; later composition edits or deletion do not rewrite its history.

Choose how many objects to make and select a G-code Revision for each piece.
A recommended Revision is only an initial selection. Changing a recommendation
later does not change the build. You can save a build without a Revision and
select it when you are ready to print. Inaccessible Models or Revisions appear
as unavailable; historical quantities and results remain.

## Queue pieces and confirm results

Specify how many pieces of this one type the selected file produces. PrintStash
proposes enough jobs for the missing units, excluding units already active or
awaiting review. Choose **Save plan** to keep the pieces per file, the number of
prints and the printer for later without queueing anything. When you come back,
PrintStash says whether the missing pieces, the Revision or the printer changed
since you saved it. If the missing pieces change while you are deciding, nothing is
queued until you review the new numbers. Confirm any excess explicitly before queuing. Each job belongs
to one build piece; plates mixing several piece types are outside this workflow.

A completed print suggests that all planned pieces are usable. A failed or
cancelled print suggests zero. Inspect the output and confirm or correct that
number: job completion alone never increases the usable count.

For four required legs, confirming three usable pieces leaves one missing.
Queueing its replacement creates another job. Confirming one usable replacement
completes the piece and keeps the earlier attempt and its result. Generic job
retry cannot reset a linked physical attempt. Result confirmations use version
checks and durable request IDs so a repeated request cannot double-count output.

Build access follows the original collection's permissions. Queuing also requires
access to the selected Model and permission to print on the selected printer.
Administrators can route parts automatically across the fleet or limit a part to
one printer group. A saved plan keeps the group when you reopen or duplicate
the build. If all the printers in a saved group only report their status,
the plan keeps the group selected and explains why you cannot queue the job.
Choose another destination or enable sending on a printer in the group.
When suitable printers are busy, queued jobs wait within the selected group.

Select **Show archived builds** to see archived runs alongside active ones.
Restore a build from the archive to edit it again. Duplicating copies its configuration with no
jobs or confirmed output. Database backups include build history and confirmations.
