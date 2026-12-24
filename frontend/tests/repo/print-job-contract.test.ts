/** Direct send and fleet clients share the published required job fields. */
import { describe, expect, expectTypeOf, it } from "vitest";
import snapshot from "../../../backend/tests/fixtures/openapi_contract.json";
import type { PrintJobFields } from "@/generated/print-job-fields";
import type { enqueueFleetJob, listFleetQueue } from "@/lib/api/fleet";
import type { sendToPrinter } from "@/lib/api/printers";
import type { PrintJobRead } from "@/types";

type Sent = Awaited<ReturnType<typeof sendToPrinter>>;
type Queued = Awaited<ReturnType<typeof listFleetQueue>>[number];

describe("print job contract", () => {
  it("uses the same job projection across fleet clients", () => {
    const job = { $ref: "#/components/schemas/PrintJobRead" };
    const send = snapshot.paths["/api/v1/printers/{printer_id}/send"].post;
    const queue = snapshot.paths["/api/v1/fleet/queue"];
    expect(send.responses[200].content["application/json"].schema).toEqual(job);
    expect(queue.post.responses[201].content["application/json"].schema).toEqual(job);
    expect(queue.get.responses[200].content["application/json"].schema.items).toEqual(job);
    expectTypeOf<Sent>().toEqualTypeOf<PrintJobRead>();
    expectTypeOf<Queued>().toEqualTypeOf<Sent>();
    expectTypeOf<Awaited<ReturnType<typeof enqueueFleetJob>>>().toEqualTypeOf<Sent>();
  });

  it("requires a nullable printer even when the stock hold is absent", () => {
    const job = snapshot.components.schemas.PrintJobRead;
    expect(job.required).toEqual(expect.arrayContaining(["printer_id", "artifact_evidence"]));
    expect(job.required).not.toContain("stock_held");
    expectTypeOf<PrintJobFields>().toExtend<Queued>();
    expectTypeOf<Queued["printer_id"]>().toEqualTypeOf<number | null>();
    expectTypeOf<Omit<PrintJobFields, "printer_id">>().not.toExtend<Queued>();
    expectTypeOf<Omit<PrintJobFields, "artifact_evidence">>().not.toExtend<Sent>();
    expectTypeOf<Queued["stock_held"]>().toEqualTypeOf<boolean | undefined>();
    expectTypeOf<Queued["artifact_evidence"]>().toEqualTypeOf<string>();
  });
});
