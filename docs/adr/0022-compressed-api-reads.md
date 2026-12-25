# Compress an API read only after a review

[nginx](../../frontend/nginx.conf) serves the app in both the web image and the single container. It compresses a fixed list of API reads and no other API response. Compression can give away a secret: when a response holds one next to text an attacker chooses, its compressed size shows how close a guess is (BREACH). The session cookie is `SameSite=Strict`, so another site cannot send these reads as the signed-in user. The list is the second defence, for the day the first one fails.

## Review values, not only names

A route joins the list when all of these hold:

- Its declared fields name no secret, and none of them is a free-form object.
- The code that writes each text field cannot put a secret in it. An address may be a plain application path, never a signed or one-time one.
- It sends no validator that a later write must match, because gzip weakens a strong `ETag`.

[The proxy tests](../../backend/tests/repo/test_proxy_config.py) hold the list and the field names. The values need a person to read the writers.

## What the review admitted

A printer's job history, the queue and the fleet summary carry names, file names, states and numbers. A print's error is one of our codes or the text the printer reported. Its links are application paths that need a session. The Models in the Library sidebar carry names, ids and a cursor with no signature.

One field did not pass at first. A failed capture of a print started at the printer kept the text of any exception, and a storage library decides what that text quotes. A failure without a code of its own is now [reported by the generic code](../../backend/app/modules/printing/printer_jobs.py), which the app already explains in words. Rows saved earlier follow the same rule.

## What it refused

- **Jobs and Background work.** A failed import records the error of the download, and that error quotes the address. Redaction removes the forms it knows, but an address with a password, or with a port and an unusual signature, can keep it. A Job's result is also a free-form object.
- **Printers, storage providers and the audit log.** They name credentials or declare no fields.

Better redaction alone would not admit Jobs. Rows written before it would keep their text, and the next kind of error would need the same proof.
