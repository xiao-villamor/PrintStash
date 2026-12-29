import { useLayoutEffect, useRef } from "react";

/** The value of the last render, for code that resumes after an `await`. */
export function useLatest<Value>(value: Value): { readonly current: Value } {
  const latest = useRef(value);
  useLayoutEffect(() => {
    latest.current = value;
  }, [value]);
  return latest;
}
