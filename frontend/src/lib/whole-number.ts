import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

/** Why `value` is not a whole number in the range, or an empty string when it is. */
export function wholeNumberProblem(value: number, min: number, max: number): string {
  return Number.isInteger(value) && value >= min && value <= max
    ? ""
    : uiText("form.wholeNumberRange", { min: formatNumber(min), max: formatNumber(max) });
}

/** A `ref` that gives form validation a control's own reason to refuse its value. */
export function fieldProblem(problem: string) {
  return (control: HTMLInputElement | null) => control?.setCustomValidity(problem);
}
