import { useId, useRef, useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";

import { NewShareLink } from "@/components/share-link";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { FieldErrors } from "@/components/ui/field-errors";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { sendPrintRequest } from "@/lib/api/sharing";
import { userMessage } from "@/lib/errors";
import { useFormValidation } from "@/lib/form-validation";
import { uiText } from "@/lib/locale";
import { createRequestKeys } from "@/lib/request-key";
import { shareUrl } from "@/lib/share-link";
import { cn } from "@/lib/utils";
import type { PrintRequestCreate, SharedModelRead } from "@/types/sharing";

type Answers = Omit<PrintRequestCreate, "request_key">;

function optional(value: string): string | null {
  return value.trim() || null;
}

/** Asks the owner to print one Model. The status link is shown once, to be saved. */
export function PrintRequestDialog({
  token,
  model,
  retentionDays,
  onClose,
}: {
  token: string;
  model: SharedModelRead;
  retentionDays: number;
  onClose: () => void;
}) {
  const formId = useId();
  const [keys] = useState(createRequestKeys);
  const open = useRef(true);
  const send = useMutation({
    mutationFn: (answers: Answers) =>
      sendPrintRequest(token, model.ref, {
        ...answers,
        request_key: keys.keyFor(JSON.stringify(answers)),
      }),
  });
  function close() {
    open.current = false;
    onClose();
  }
  if (send.data) {
    const url = shareUrl(send.data.url);
    return (
      <Modal
        open
        onClose={close}
        title={uiText("sharing.requestSent")}
        description={uiText("sharing.requestSentHelp")}
        footer={
          <>
            <Button type="button" variant="outline" onClick={close}>
              {uiText("Close")}
            </Button>
            <Button asChild>
              <a href={url}>{uiText("sharing.openStatus")}</a>
            </Button>
          </>
        }
      >
        <NewShareLink url={url} label={uiText("sharing.statusLink")} current={() => open.current} />
      </Modal>
    );
  }
  return (
    <Modal
      open
      onClose={close}
      dismissible={!send.isPending}
      title={uiText("sharing.askForPrint")}
      description={model.name}
      footer={
        <>
          <Button type="button" variant="outline" disabled={send.isPending} onClick={close}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={formId} loading={send.isPending}>
            {uiText("sharing.sendRequest")}
          </Button>
        </>
      }
    >
      <PrintRequestForm
        id={formId}
        retentionDays={retentionDays}
        onSubmit={(answers) => {
          if (!send.isPending) send.mutate(answers);
        }}
      />
      {send.error && <ErrorState className="mt-4" message={userMessage(send.error)} />}
    </Modal>
  );
}

function PrintRequestForm({
  id,
  retentionDays,
  onSubmit,
}: {
  id: string;
  retentionDays: number;
  onSubmit: (answers: Answers) => void;
}) {
  const field = useId();
  const validation = useFormValidation();
  const [name, setName] = useState("");
  const [contact, setContact] = useState("");
  const [quantity, setQuantity] = useState("1");
  const [wish, setWish] = useState("");
  const [message, setMessage] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSubmit({
      name: name.trim(),
      contact: optional(contact),
      quantity: Number(quantity),
      material_wish: optional(wish),
      message: optional(message),
    });
  }

  return (
    <form
      id={id}
      {...validation.formProps}
      onSubmit={(event) => void validation.handle(event, submit)}
      className="space-y-4"
    >
      <FieldErrors errors={validation.errors}>
        <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_8rem]">
          <FormField label={uiText("sharing.yourName")} htmlFor={`${field}-name`}>
            <Input
              id={`${field}-name`}
              data-autofocus
              required
              pattern=".*\S.*"
              maxLength={80}
              autoComplete="name"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </FormField>
          <FormField label={uiText("Quantity")} htmlFor={`${field}-quantity`}>
            <Input
              id={`${field}-quantity`}
              type="number"
              required
              min={1}
              max={100}
              step={1}
              value={quantity}
              onChange={(event) => setQuantity(event.target.value)}
            />
          </FormField>
        </div>
        <FormField label={uiText("sharing.contact")} htmlFor={`${field}-contact`} optional>
          <Input
            id={`${field}-contact`}
            maxLength={200}
            placeholder={uiText("sharing.contactPlaceholder")}
            value={contact}
            onChange={(event) => setContact(event.target.value)}
          />
        </FormField>
        <FormField label={uiText("sharing.materialWish")} htmlFor={`${field}-wish`} optional>
          <Input
            id={`${field}-wish`}
            maxLength={200}
            value={wish}
            onChange={(event) => setWish(event.target.value)}
          />
        </FormField>
        <FormField label={uiText("sharing.message")} htmlFor={`${field}-message`} optional>
          <textarea
            id={`${field}-message`}
            rows={4}
            maxLength={1000}
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            className={cn(inputClasses, "h-auto resize-none py-2")}
          />
        </FormField>
        <p className="text-xs text-muted-foreground">
          {uiText("sharing.retention", { count: retentionDays })}
        </p>
      </FieldErrors>
    </form>
  );
}
