# Remove snapshots only after a person reviews them

Encrypted repositories grow with every snapshot. Several snapshots share the same stored data, so removing one by mistake loses a date, and damaging shared data loses several. PrintStash therefore never removes a snapshot on its own. The [retention code](../../backend/app/modules/backups/rustic/retention.py) runs only from a request of an administrator.

## Ask twice, and look again both times

Removal has two steps. *Forget* takes snapshots off the list. *Prune* returns their space. Each needs its own preview and its own confirmation.

A preview returns a token for each step that is possible, signed with the installation's secrets key and valid for fifteen minutes. A token names its step, so the review of one cannot confirm the other. It holds a digest of every fact that decided the preview: the repository and its revision, the policy, the listed snapshots, which of them would go, and the verified one that stays. A confirmation reads the repository and the database again and compares. Any difference cancels the removal, and so does a preview that was already used.

We compared this with sending the list of snapshots back from the browser. That list would say what to delete, but not that the reasons still hold.

## Show what a prune can do, and what nobody knows yet

The review of a forget is a list of snapshots. A prune removes none, so it shows storage instead: what the repository holds, and what an earlier prune marked. The marked data is the most that this run can delete, because Rustic keeps a marked pack that is in use again. If nothing is marked, the preview says that this run frees no space yet.

It also says that the amount of newly unused data is unknown. Rustic 0.12.1 works that out in a dry run, but prints it only as rounded text for people. Reading that text would break without notice when its wording changes, and a wrong number in a deletion review is worse than none. We still make the dry run, because it fails when Rustic cannot carry out the prune. The numbers come from the JSON of `repoinfo`.

The prune token also covers a fingerprint of that JSON. A changed count or size of packs, index files or stored blocks cancels the prune.

## Remove only what this installation can prove it made on a schedule

A snapshot can go only if all of these agree:

- This installation created the repository. One that was opened from elsewhere is never cleaned.
- A completed task here published that exact snapshot, on a schedule. A copy is proven through the task that created its source.
- Its tags, manifest digest, date and catalogue entry match that task.
- The policy no longer needs it. The policy keeps the newest scheduled snapshot of each recent day, ISO week and month, in UTC, and counts only periods that have one.
- No valid export or download depends on it, and no replica can still retry its copy.

Everything else stays: manual snapshots, unknown ones, and those made after the backup of a restored database. Protecting too much costs space. The other mistake cannot be undone.

## Refuse when something is unclear

Nothing is removed while other work on the repository is pending, while a restore is unresolved, or when the listing lacks a snapshot that the catalogue knows. At least one snapshot that stays must have been verified. Before a forget, Rustic reads that snapshot's data completely. Before a prune, it reads the whole repository, and afterwards that snapshot again. This is slow and can cost money on remote storage, but it happens only when somebody asks for it.

These checks take time, so the comparison runs once more after them, just before the removal. Rustic does not lock a repository against another program between that comparison and the removal. The administrator stays responsible for letting only one installation write to it.

## Let a day pass before pruning

A prune becomes available 24 hours after the last forget or prune ended. Rustic also waits: a prune first marks unused data and deletes it in a later run, at least 23 hours after that. Our delay means the second run can finish the work, and gives time to notice a mistake. PrintStash passes none of the options that shorten Rustic's wait. Rustic also keeps stored blocks that are still partly in use, so the space returned can be less than the removed snapshots seemed to take.

A removal that broke off has no known end. The next prune then needs a complete repository check that was requested after it, and the preview asks for one. A removal that was refused before it wrote anything does not count.

## Verify

The [policy tests](../../backend/tests/integration/modules/backups/rustic/test_retention.py) cover each refusal. The [repository tests](../../backend/tests/contract/modules/backups/rustic/test_retention.py) clean a real repository with shared data and export every date that stays, also after a prune that breaks off.
