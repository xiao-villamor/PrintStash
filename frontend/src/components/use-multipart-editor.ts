import { useEffect, useRef, useState } from "react";

import { useFormValidation } from "@/lib/form-validation";

/**
 * The checks of a set's editor. The server knows which names are taken, so a refused name
 * joins the field errors and takes the focus once it has been marked on its field.
 */
export function useMultipartEditor() {
  const validation = useFormValidation();
  const { validate } = validation;
  const editor = useRef<HTMLFormElement>(null);
  const [takenName, setTakenName] = useState<string | null>(null);
  useEffect(() => {
    if (takenName !== null && editor.current) validate(editor.current);
  }, [takenName, validate]);
  return {
    validation,
    editor,
    takenName,
    setTakenName,
    isValid: () => !editor.current || validate(editor.current),
  };
}
