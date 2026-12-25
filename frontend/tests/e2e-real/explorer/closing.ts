/** Do each of these, whatever becomes of the others, and give back why some of them failed. */
export async function failuresAmong(tasks: (() => Promise<void>)[]): Promise<string[]> {
  const reasons: string[] = [];
  for (const task of tasks) {
    try {
      await task();
    } catch (error) {
      reasons.push(error instanceof Error ? error.message : String(error));
    }
  }
  return reasons;
}

/**
 * Do some work and then end everything it used.
 *
 * What could not be ended is told beside the result and never takes its place. If the work
 * failed as well, its own error is the one that is thrown, and it tells both.
 */
export async function thenClose<Result>(
  work: () => Promise<Result>,
  tasks: (() => Promise<void>)[],
): Promise<{ result: Result; unclosed: string[] }> {
  let result: Result;
  try {
    result = await work();
  } catch (error) {
    const unclosed = await failuresAmong(tasks);
    if (!unclosed.length) throw error;
    const reason = error instanceof Error ? error.message : String(error);
    const message = `${reason}\nEnding it also failed: ${unclosed.join("; ")}`;
    throw new Error(message, { cause: error });
  }
  return { result, unclosed: await failuresAmong(tasks) };
}
