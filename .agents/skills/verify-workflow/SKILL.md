---
name: verify-workflow
description: Verify in a running PrintStash that a user can really do something, with evidence. Covers uploading G-code, organising the Library and Trash, queueing prints, backup and restore, and access grants. Use when asked whether a workflow works, or to try or demonstrate one.
---

# Verify a workflow

You act as the user in Chromium, on a disposable installation, and judge from
evidence. One reference holds what is particular to each workflow. Read it first:

| The user wants to | `<workflow>` |
| --- | --- |
| Upload a sliced file and see its Model, facts and thumbnail | [upload](references/upload.md) |
| Use collections, tags, moves, Trash and restore | [organise](references/organise.md) |
| Queue a print, watch it finish and release the bed | [print](references/print.md) |
| Recover from a loss with a backup | [backup](references/backup.md) |
| Give another person access and take it away | [access](references/access.md) |

Run every `pnpm` command from `frontend/`. The
[harness](../../../frontend/tests/e2e-real/harness/README.md) owns them and says what
it needs installed. Chromium comes from `pnpm exec playwright install chromium`.
The paths below stay in ignored `reports/`. If one is taken by another run, choose
another name for it in every step.

## Steps

1. **Locate** the code with the reference, so that you know which layer each step
   exercises. Done when you can name the route and the function behind the user's action.
2. **Start** an installation. The first start builds the web application, which takes up
   to a minute. Every run of a workflow uses new names, so one installation serves several.
   Done when it prints the addresses.

   ```bash
   pnpm harness start ../reports/verify/home
   ```

3. **Diagnose** it. Done when all three services say `ready`. Anything else is a problem
   of the environment and says nothing about the product.

   ```bash
   pnpm harness diagnose ../reports/verify/home
   ```

4. **Act** as the user, in one of the workflows of the table. Done when it prints
   the `evidence:` directory. Exit code 0 means that every step passed and that the
   browser reported no problem its user was not told about.

   ```bash
   pnpm harness act ../reports/verify/home <workflow> ../reports/verify/<workflow>-1
   ```

5. **Observe** the [evidence](../../../frontend/tests/e2e-real/harness/README.md#evidence-of-act),
   whatever the exit code was. Open the screenshots and read `evidence.json`. Then ask the
   installation again, with a session that the workflow did not use:

   ```bash
   pnpm harness observe ../reports/verify/home
   ```

   Done when every row of **Healthy** in the reference has a value that you read yourself.
6. **Prove** the verdict.
   - *Works*: exit code 0, every healthy row holds, and the reference's test passes.
     That test covers the same promise without a browser. Its command starts at the root
     of the repository.
   - *Broken*: a healthy row does not hold while `diagnose` is still `ready`. Repeat
     steps 4 and 5 in a new evidence directory after
     `pnpm harness reset ../reports/verify/home --isolated`. A defect comes back. Follow
     **Not healthy** to the layer at fault and quote the code there.
   - *Inconclusive*: a service or Chromium failed. Say which, and give no verdict on the
     product.
7. **Clean**, also after a failure. Copy what you need from the logs first, because they
   are deleted with the installation. The evidence stays. Done when a second `clean` also
   succeeds.

   ```bash
   pnpm harness clean ../reports/verify/home
   ```

Report the verdict, the evidence directory, the healthy rows with the values you read, and
what you did not check.

## Another question than the ready one

Copy the closest [workflow](../../../frontend/tests/e2e-real/workflows/upload.spec.ts) to a
new `.spec.ts` in the same directory and change its steps. `act` accepts its file name at
once. Take the user's actions from
[util.ts](../../../frontend/tests/e2e-real/util.ts), end each with a `workflow.step`, and
keep what you read with `workflow.fact`. Delete the copy when you finish, unless it was
asked for.
