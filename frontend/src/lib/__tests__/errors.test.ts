/*
 * Turning whatever came back from the API into something a person can act on.
 *
 * Three shapes arrive here and only one of them is an `ApiError`: a FastAPI
 * `{"detail": "..."}` body, a bare HTTP status with an unparseable body, and a
 * `fetch` rejection that never reached the server at all. All three have to end
 * as a code the UI can branch on and a sentence a user can read, because the
 * alternative is the raw string — and "TypeError: Failed to fetch" in a toast is
 * indistinguishable from a bug in PrintStash.
 *
 * `isAuthError` is the one flag with behaviour attached: it drives the automatic
 * token refresh, so a 401 that failed to be recognised logs the user out, and a
 * 500 wrongly recognised as one puts them in a refresh loop.
 *
 * Unknown codes use a localized recovery message; technical codes remain in ApiError.
 */

import { describe, expect, it } from "vitest";

import {
  ApiError,
  getErrorMessage,
  isConnectionFailure,
  parseApiError,
  userMessage,
} from "@/lib/errors";
import { uiText } from "@/lib/locale";

describe("getErrorMessage for Bambu refusals", () => {
  it.each(["bambu_commands_unauthorized", "bambu_command_not_accepted"])(
    "names Developer Mode for %s",
    (code) => {
      expect(getErrorMessage(code)).toContain("Developer Mode");
    },
  );

  it("leads from a refused start to sending the file", () => {
    expect(getErrorMessage("bambu_commands_unauthorized")).toContain(
      "send the file and start it on the printer’s screen",
    );
  });

  it.each([
    ["bambu_ftps_storage_full", "no space left"],
    ["bambu_ftps_storage_unavailable", "could not save the file"],
    ["bambu_ftps_timeout", "connection to the printer was lost"],
    ["bambu_ftps_connection_reset", "connection to the printer was lost"],
    ["bambu_ftps_eof", "connection to the printer was lost"],
    ["bambu_ftps_transport_error", "connection to the printer was lost"],
    ["bambu_ftps_tls_error", "connection to the printer was lost"],
    ["bambu_ftps_server_rejected", "did not complete the transfer"],
    ["bambu_ftps_size_mismatch", "did not complete the transfer"],
    ["bambu_ftps_authentication_failed", "access code"],
  ])("says what stopped a transfer that failed with %s", (code, said) => {
    const cause = new ApiError(502, code, "");
    expect(userMessage(cause)).toContain(said);
  });

  it.each([
    ["bambu_several_nozzles_unsupported", "several nozzles"],
    ["bambu_model_unknown", "serial number"],
    ["bambu_command_outcome_unknown", "Check the printer"],
  ])("explains %s", (code, words) => {
    expect(getErrorMessage(code)).toContain(words);
  });
});

describe("getErrorMessage for print commands", () => {
  it.each([
    ["printer_command_in_progress", "still working"],
    ["printer_command_unconfirmed", "Look at the printer"],
  ])("explains %s", (code, words) => {
    expect(getErrorMessage(code)).toContain(words);
  });
});

describe("getErrorMessage for a file the printer could not find", () => {
  it.each([
    ["printer_file_not_visible", "does not see this file yet"],
    ["printer_file_list_too_large", "Delete old files"],
  ])("explains %s", (code, words) => {
    expect(getErrorMessage(code)).toContain(words);
    expect(getErrorMessage(code)).toContain("nothing was started");
  });
});

describe("getErrorMessage for a file list that ran out of time", () => {
  it("says that the list did not change", () => {
    expect(getErrorMessage("printer_file_list_timeout")).toContain("did not change");
  });
});

describe("ApiError", () => {
  it("flags 401 as an auth error", () => {
    expect(new ApiError(401, "not_authenticated", "").isAuthError).toBe(true);
    expect(new ApiError(500, "boom", "").isAuthError).toBe(false);
  });

  it("flags the 'already_configured' 409 as unconfigured", () => {
    expect(new ApiError(409, "already_configured", "").isUnconfigured).toBe(true);
    expect(new ApiError(409, "duplicate_slug", "").isUnconfigured).toBe(false);
    expect(new ApiError(400, "already_configured", "").isUnconfigured).toBe(false);
  });
});

describe("getErrorMessage", () => {
  it("explains how to recover from a withdrawn print revision", () => {
    const conflict = new ApiError(409, "revision_unavailable", "");
    expect(userMessage(conflict)).toBe(
      "This revision is no longer available. Choose another revision.",
    );
  });

  it.each([
    ["backup_member_missing", /not a valid PrintStash backup/i],
    ["backup_member_size_mismatch", /not a valid PrintStash backup/i],
    ["backup_member_hash_mismatch", /not a valid PrintStash backup/i],
    ["backup_telemetry_invalid", /not a valid PrintStash backup/i],
    ["backup_restore_key_outside_storage", /same storage location/i],
    ["backup_storage_namespace_mismatch", /same storage location/i],
  ] as const)("explains why a backup was refused with %s", (code, reason) => {
    expect(userMessage(new ApiError(409, code, ""))).toMatch(reason);
  });

  it.each([
    ["url_target_not_public", /download the file and attach it/i],
    ["staging_expired", /capture the source again/i],
    ["provider_auth_failed", /reconnect the provider in settings/i],
    ["browser_device_name_in_use", /choose a different name/i],
    ["resolve_failed", /check access or attach/i],
  ] as const)("offers recovery for capture error %s", (code, action) => {
    expect(getErrorMessage(code)).toMatch(action);
  });

  it.each([
    [
      "document_import_result_missing",
      "A saved guide was removed. Review or restore it before retrying.",
    ],
    [
      "document_import_intent_mismatch",
      "A saved guide was moved or assigned elsewhere. Review that change before retrying.",
    ],
    [
      "multipart_model_slug_exists",
      "A Multipart with this name already exists. Rename it or review a new import with another name.",
    ],
    [
      "source_cover_invalid",
      "The selected cover is not a valid JPEG, PNG or WebP image within the size limits.",
    ],
    [
      "archive_document_missing",
      "A selected guide is missing from the archive. Prepare and review the archive again.",
    ],
    [
      "archive_cover_missing",
      "The selected cover is missing from the archive. Prepare and review the archive again.",
    ],
  ])("explains archive recovery for %s", (code, expected) => {
    expect(getErrorMessage(code)).toBe(expected);
  });
  it.each([
    {
      code: "storage_write_unverified",
      says: "Not saved: storage could not be verified. An administrator can fix this in Settings → Storage.",
    },
    {
      code: "storage_root_unavailable",
      says: "A storage folder is unavailable. An administrator can check it in Settings → Storage.",
    },
  ])("names the storage as the cause of a refused upload for $code", ({ code, says }) => {
    expect(getErrorMessage(code)).toBe(says);
  });
  it.each([
    ["en", "Enter a valid http(s) URL for a model page or file."],
    ["es", "Introduce una URL http(s) válida de una página de modelo o un archivo."],
  ])("explains rejected input without blaming connectivity in %s", (locale, expected) => {
    localStorage.setItem("printstash.locale", locale);
    try {
      expect(userMessage(new ApiError(400, "url_invalid", ""))).toBe(expected);
    } finally {
      localStorage.removeItem("printstash.locale");
    }
  });

  it.each([
    [
      "en",
      "Could not connect to the printer. Check its address and network connection, then retry.",
    ],
    [
      "es",
      "No se pudo conectar con la impresora. Comprueba su dirección y conexión de red e inténtalo de nuevo.",
    ],
  ])("identifies a printer connection failure in %s", (locale, expected) => {
    localStorage.setItem("printstash.locale", locale);
    try {
      expect(userMessage(new ApiError(502, "provider_transport_error", ""))).toBe(expected);
    } finally {
      localStorage.removeItem("printstash.locale");
    }
  });

  it.each([
    ["en", "Resolve print outcome"],
    ["es", "Confirmar el resultado de la impresión"],
    ["de", "Druckergebnis klären"],
    ["fr", "Confirmer le résultat de l’impression"],
    ["ja", "プリント結果を確定"],
    ["zh-CN", "确认打印结果"],
  ])("points an unanswered start to the action that closes it in %s", (locale, action) => {
    localStorage.setItem("printstash.locale", locale);
    try {
      const message = userMessage(new ApiError(409, "start_unanswered", ""));
      expect(uiText("Resolve print outcome")).toBe(action);
      expect(message).toContain(action);
      expect(message).toContain(uiText("Recent"));
      expect(message).not.toContain("start_unanswered");
    } finally {
      localStorage.removeItem("printstash.locale");
    }
  });

  it.each([
    ["queue_job_not_resolvable", /refresh the queue/i],
    ["printer_still_active", /wait for it to finish or cancel it/i],
  ])("explains why a job cannot be closed for %s", (code, action) => {
    expect(userMessage(new ApiError(409, code, ""))).toMatch(action);
  });

  it("names an unknown code so a report can quote it", () => {
    expect(getErrorMessage("future_error_code")).toBe(
      "This request could not be completed. Try again. Error: future_error_code",
    );
  });

  it("quotes a recorded failure reason that is not a code", () => {
    expect(getErrorMessage("list index out of range")).toBe(
      "This request could not be completed. Try again. Error: list index out of range",
    );
  });

  it("names a bare HTTP status as one", () => {
    expect(getErrorMessage("502")).toBe(
      "This request could not be completed. Try again. Error: HTTP 502",
    );
  });

  it("adds nothing when there is no reason to quote", () => {
    expect(getErrorMessage("unknown")).toBe("This request could not be completed. Try again.");
  });

  it("explains an unreadable mounted library folder", () => {
    expect(getErrorMessage("root_path_unreadable")).toMatch(/container mount and permissions/i);
  });

  // A refused rename or move must say which rule it broke and what to do next;
  // "could not be completed" leaves the user retrying the same name (#809).
  it.each([
    ["collection_already_exists", /already in this folder\. Choose another name or destination/],
    ["collection_name_in_trash", /still holds that name.*Settings → Trash/],
    ["collection_path_conflict", /subfolder of this collection would clash/],
    ["collection_busy", /in progress\. Try again/],
  ])("explains the collection conflict %s", (code, sentence) => {
    const message = userMessage(new ApiError(409, code, ""));
    expect(message).toMatch(sentence);
    expect(message).not.toMatch(/could not be completed/);
  });

  // A refused Trash restore or purge names what still needs the collection,
  // never a bare 409, so the administrator knows what to move first (#815).
  it.each([
    ["collection_has_children", /still has subfolders/],
    ["collection_has_models", /still contains models or multipart sets/],
    ["collection_has_documents", /still contains documents/],
    ["collection_has_active_imports", /Pending Import still targets this collection/],
    ["collection_used_by_external_library", /External Library still files into this collection/],
    ["collection_parent_in_trash", /parent folder is in the Trash/],
    ["root_collection_admin_required", /restore the folder first/],
  ])("explains the Trash refusal %s", (code, sentence) => {
    const message = userMessage(new ApiError(409, code, ""));
    expect(message).toMatch(sentence);
    expect(message).not.toMatch(/could not be completed/);
  });

  it("explains an analysis conflict without implying the server is down", () => {
    const message = userMessage(new ApiError(409, "similarity_run_active", ""));
    expect(message).toMatch(/analysis for this scope is already running/i);
    expect(message).not.toMatch(/server/i);
  });
});

describe("parseApiError", () => {
  it("returns the same instance when given an ApiError", () => {
    const original = new ApiError(404, "model_not_found", "body");
    expect(parseApiError(original)).toBe(original);
  });

  it("extracts status and the FastAPI detail code from an HTTP message", () => {
    const err = parseApiError(new Error('HTTP 404: {"detail":"model_not_found"}'));
    expect(err.status).toBe(404);
    expect(err.code).toBe("model_not_found");
  });

  it("falls back to the status string when the body is not JSON", () => {
    const err = parseApiError(new Error("HTTP 502: upstream is down"));
    expect(err.status).toBe(502);
    expect(err.code).toBe("502");
    expect(err.detail).toBe("upstream is down");
  });

  it("falls back to the status string for structured validation details", () => {
    const err = parseApiError(new Error('HTTP 422: {"detail":[{"loc":["body","name"]}]}'));

    expect(err.status).toBe(422);
    expect(err.code).toBe("422");
  });

  it("preserves the code from a structured storage-risk conflict", () => {
    const err = parseApiError(
      new Error(
        'HTTP 409: {"detail":{"code":"storage_risk_confirmation_required","tier":"guarded","required_confirmation":"confirm_storage_risk=true"}}',
      ),
    );

    expect(err.status).toBe(409);
    expect(err.code).toBe("storage_risk_confirmation_required");
    expect(userMessage(err)).toMatch(/confirmation/i);
  });

  it("returns a status-0 'unknown' error for unrecognised input", () => {
    const err = parseApiError("a plain string");
    expect(err.status).toBe(0);
    expect(err.code).toBe("unknown");
    expect(err.detail).toBe("a plain string");
  });

  it("maps fetch failures to an actionable network code", () => {
    const err = parseApiError(new TypeError("Failed to fetch"));
    expect(err.code).toBe("network_unreachable");
    expect(userMessage(err)).toMatch(/PrintStash is running/i);
  });

  it.each(["Failed to fetch", "NetworkError when attempting to fetch resource.", "Load failed"])(
    "maps the %s fetch rejection to the network code",
    (message) => {
      expect(parseApiError(new TypeError(message)).code).toBe("network_unreachable");
    },
  );

  it("keeps a TypeError thrown by page code apart from a network failure", () => {
    // What a plain-HTTP origin raised before any request: `crypto.subtle` is undefined.
    const err = parseApiError(
      new TypeError("Cannot read properties of undefined (reading 'digest')"),
    );
    expect(err.code).toBe("browser_error");
    expect(err.detail).toMatch(/digest/);
    expect(userMessage(err)).toMatch(/reload the page/i);
    expect(userMessage(err)).not.toMatch(/PrintStash is running/i);
  });

  it("treats a bare snake_case message as a server detail code", () => {
    // Failed background jobs surface a bare code with no HTTP envelope.
    const err = parseApiError(new Error("url_not_a_direct_file"));
    expect(err.status).toBe(0);
    expect(err.code).toBe("url_not_a_direct_file");
    expect(userMessage(err)).toMatch(/direct file/i);
  });

  it("handles non-error, non-string values", () => {
    const err = parseApiError({ weird: true });
    expect(err.code).toBe("unknown");
    expect(err.detail).toBe("Unknown error");
  });
});

describe("provider connection errors", () => {
  it("explains missing MyMiniFactory application setup", () => {
    expect(userMessage(new Error('HTTP 503: {"detail":"provider_not_configured"}'))).toMatch(
      /MyMiniFactory.*server|server.*MyMiniFactory/i,
    );
  });

  it("identifies rejected Cults credentials", () => {
    expect(userMessage(new Error('HTTP 400: {"detail":"provider_auth_failed"}'))).toMatch(
      /Cults.*credentials|credentials.*Cults/i,
    );
  });

  it("explains a temporary provider outage", () => {
    expect(userMessage(new Error('HTTP 503: {"detail":"provider_retry_exhausted"}'))).toMatch(
      /provider.*unavailable|provider.*later/i,
    );
  });

  it("explains a rejected printer inventory", () => {
    const message = userMessage(new ApiError(502, "provider_invalid_response", "", "abc123"));
    expect(message).toBe(
      "The provider sent an invalid response. Try again later. Reference: abc123",
    );
  });

  it("explains an invalid provider response", () => {
    expect(userMessage(new Error('HTTP 502: {"detail":"provider_response_invalid"}'))).toMatch(
      /provider.*response/i,
    );
  });
});

describe("getErrorMessage", () => {
  it("maps known codes to friendly copy", () => {
    expect(getErrorMessage("invalid_credentials")).toBe("Invalid username or password.");
    expect(getErrorMessage("collection_not_empty")).toMatch(/still has models/);
    expect(getErrorMessage("archive_blob_hash_mismatch")).toMatch(/Vault audit/);
    expect(getErrorMessage("artifact_upload_file_mismatch")).toMatch(/same file/);
    expect(getErrorMessage("staging_capacity_exceeded")).toMatch(/uploads are in progress/);
  });

  it("gives unknown codes the localized recovery message", () => {
    expect(getErrorMessage("some_new_code")).toMatch(/^This request could not be completed\./);
  });

  it("gives an unexpected server failure its reference", () => {
    expect(userMessage(new ApiError(500, "internal_server_error", "", "3f9a1c2b4d5e"))).toBe(
      "The server had a problem. Try again in a moment. Reference: 3f9a1c2b4d5e",
    );
  });

  it("names an unexplained server failure's code", () => {
    expect(userMessage(new ApiError(503, "index_rebuild_unavailable", ""))).toBe(
      "The server had a problem. Try again in a moment. Error: index_rebuild_unavailable",
    );
  });

  it("keeps a server failure's free-text detail out of the message", () => {
    // A 5xx detail that is not a code can carry internals such as paths or
    // provider responses; only a code is safe to repeat to the user.
    expect(
      userMessage(new ApiError(503, "internal private detail at /srv/data", "", "3f9a1c2b4d5e")),
    ).toBe("The server had a problem. Try again in a moment. Reference: 3f9a1c2b4d5e");
  });

  it("names a server failure's bare HTTP status", () => {
    expect(userMessage(new ApiError(502, "502", ""))).toBe(
      "The server had a problem. Try again in a moment. Error: HTTP 502",
    );
  });

  it("adds the reference to an explained server failure", () => {
    expect(userMessage(new ApiError(500, "backup_download_failed", "", "3f9a1c2b4d5e"))).toMatch(
      / Reference: 3f9a1c2b4d5e$/,
    );
  });

  it("reads the reference from a server error body", () => {
    expect(
      parseApiError(
        new Error('HTTP 500: {"detail":"internal_server_error","request_id":"3f9a1c2b4d5e"}'),
      ).requestId,
    ).toBe("3f9a1c2b4d5e");
  });

  it("userMessage parses then maps in one step", () => {
    expect(userMessage(new Error('HTTP 401: {"detail":"invalid_credentials"}'))).toBe(
      "Invalid username or password.",
    );
  });

  it("explains an ownership conflict without claiming the server is unreachable", () => {
    const message = userMessage(new Error('HTTP 409: {"detail":"storage_ownership_unverified"}'));

    expect(message).toMatch(/ownership/i);
    expect(message).toMatch(/not deleted/i);
    expect(message).not.toMatch(/reach(ing)? the server/i);
  });
});

describe("localized error recovery", () => {
  it("explains why a mounted slice cannot reclaim its previous name", () => {
    localStorage.setItem("printstash.locale", "es");
    try {
      const error = new ApiError(409, "slicing_trial_path_in_use", "");
      expect(userMessage(error)).toContain("Revisa el archivo actual");
    } finally {
      localStorage.removeItem("printstash.locale");
    }
  });

  it("localizes error recovery", () => {
    localStorage.setItem("printstash.locale", "es");
    try {
      expect(getErrorMessage("invalid_credentials")).toBe("Usuario o contraseña incorrectos.");
      expect(getErrorMessage("artifact_upload_expired")).toBe(
        "Esta subida ha caducado. Iníciala de nuevo.",
      );
      expect(getErrorMessage("storage_ownership_unverified")).toMatch(/almacenamiento/);
      expect(getErrorMessage("storage_risk_confirmation_required")).toMatch(/confirmar/);
      expect(getErrorMessage("future_backend_code")).toBe(
        "No se pudo completar esta solicitud. Inténtalo de nuevo. Error: future_backend_code",
      );
      expect(userMessage(new ApiError(500, "internal_server_error", "", "3f9a1c2b4d5e"))).toBe(
        "El servidor tuvo un problema. Inténtalo de nuevo en un momento. Referencia: 3f9a1c2b4d5e",
      );
    } finally {
      localStorage.removeItem("printstash.locale");
    }
  });
});

describe("isConnectionFailure", () => {
  it.each([
    ["Chromium", new TypeError("Failed to fetch")],
    ["Chromium mid-answer", new TypeError("network error")],
    ["Firefox", new TypeError("NetworkError when attempting to fetch resource.")],
    ["Safari", new TypeError("The network connection was lost.")],
    ["a proxy's own page", new ApiError(502, "502", "<html>Bad Gateway</html>")],
    ["a proxy timeout", new ApiError(504, "504", "")],
  ])("recognizes %s", (_label, cause) => {
    expect(isConnectionFailure(cause)).toBe(true);
  });

  it.each([
    ["a page fault", new TypeError("undefined is not a function")],
    ["a cancellation", new DOMException("Upload paused", "AbortError")],
    ["a server refusal", new ApiError(503, "restore_in_progress", "")],
    ["a server fault", new ApiError(500, "internal_server_error", "")],
    ["an unexplained server fault", new ApiError(500, "500", "")],
    ["a missing resource", new ApiError(404, "404", "")],
  ])("keeps %s final", (_label, cause) => {
    expect(isConnectionFailure(cause)).toBe(false);
  });
});

describe("a print sent from a slicer that was not queued", () => {
  it.each([
    "slicer_upload_missing",
    "slicer_key_not_allowed",
    "slicer_print_cancelled",
    "slicer_print_interrupted",
    "slicer_print_restored",
  ])("explains %s", (code) => {
    const generic = getErrorMessage("unknown");

    expect(getErrorMessage(code)).not.toBe(generic);
    expect(getErrorMessage(code)).not.toContain("slicer.");
  });
});
