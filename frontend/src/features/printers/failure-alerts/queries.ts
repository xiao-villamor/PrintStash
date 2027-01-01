import { queryOptions, skipToken, useMutation, useQueryClient } from "@tanstack/react-query";

import { cancelJob } from "@/lib/api/jobs";
import {
  dismissFailureAlert,
  failureAlertPhotoPath,
  getFailureDetector,
  getPrinterFailureAlerts,
  installFailureModel,
  listPrintPhotos,
  removeFailureDetector,
  saveFailureDetector,
  savePrinterFailureAlerts,
  type FailureAlert,
  type FailureAlertChoice,
  type PrinterFailureAlerts,
} from "@/lib/api/failure-alerts";
import { getAuthenticatedBlob } from "@/lib/api/request";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";

const DETECTOR_KEY = ["failure-detector"] as const;
const printerKey = (printer: number) => ["printers", printer, "failure-alerts"] as const;

const pastAlertsKey = (printer: number) => [...printerKey(printer), "past"] as const;

const WATCHED_REFRESH = 15_000;
const INSTALLING_REFRESH = 1_000;

function mayWatch(alerts: PrinterFailureAlerts | undefined) {
  return alerts !== undefined && alerts.status !== "off" && alerts.status !== "not_configured";
}

export function failureDetectorOptions() {
  return queryOptions({
    queryKey: DETECTOR_KEY,
    queryFn: ({ signal }) => getFailureDetector(signal),
    staleTime: 0,
    retry: false,
    refetchInterval: ({ state }) =>
      state.data?.model?.installation?.state === "installing" ? INSTALLING_REFRESH : false,
  });
}

/** A printer that is not watched is read once and not asked about again. */
export function printerFailureAlertsOptions(printer: number) {
  return queryOptions({
    queryKey: printerKey(printer),
    queryFn: ({ signal }) => getPrinterFailureAlerts(printer, signal),
    staleTime: 0,
    refetchInterval: ({ state }) => (mayWatch(state.data) ? WATCHED_REFRESH : false),
  });
}

export function failureAlertPhotoOptions(printer: number, alert: FailureAlert) {
  const { job_id: job, photo_id: photo } = alert;
  return queryOptions({
    queryKey: [...printerKey(printer), "photo", photo],
    queryFn:
      photo === null
        ? skipToken
        : ({ signal }) => getAuthenticatedBlob(failureAlertPhotoPath(printer, job, photo), signal),
    staleTime: Infinity,
    retry: 1,
  });
}

export function pastFailureAlertsOptions(printer: number, job: number) {
  return queryOptions({
    queryKey: [...pastAlertsKey(printer), job],
    queryFn: ({ signal }) => listPrintPhotos(printer, job, signal),
    staleTime: 0,
    retry: false,
    select: (photos) =>
      photos.flatMap(({ id, alert }) =>
        alert ? [{ ...alert, id, path: failureAlertPhotoPath(printer, job, id) }] : [],
      ),
  });
}

export function useFailureDetectorCommands() {
  const client = useQueryClient();
  const printersChanged = () =>
    client.invalidateQueries({
      predicate: ({ queryKey }) => queryKey[0] === "printers" && queryKey[2] === "failure-alerts",
    });
  return {
    save: useMutation({
      mutationFn: saveFailureDetector,
      gcTime: 0,
      onSuccess: (state) => {
        toast.success(uiText("failureAlerts.saved"));
        client.setQueryData(DETECTOR_KEY, state);
        void printersChanged();
      },
    }),
    remove: useMutation({
      mutationFn: removeFailureDetector,
      onSuccess: async () => {
        void printersChanged();
        await client.invalidateQueries({ queryKey: DETECTOR_KEY });
      },
    }),
  };
}

export function useFailureModelCommands() {
  const client = useQueryClient();
  return {
    install: useMutation({
      mutationFn: installFailureModel,
      onSuccess: (state) => client.setQueryData(DETECTOR_KEY, state),
    }),
    cancel: useMutation({
      mutationFn: (job: string) => cancelJob(job),
      onSettled: () => client.invalidateQueries({ queryKey: DETECTOR_KEY }),
    }),
  };
}

export function usePrinterFailureAlertCommands(printer: number) {
  const client = useQueryClient();
  const accept = (alerts: PrinterFailureAlerts) => {
    client.setQueryData(printerKey(printer), alerts);
    void client.invalidateQueries({ queryKey: ["fleet"] });
    void client.invalidateQueries({ queryKey: pastAlertsKey(printer) });
  };
  return {
    save: useMutation({
      mutationFn: (choice: FailureAlertChoice) => savePrinterFailureAlerts(printer, choice),
      onSuccess: accept,
    }),
    dismiss: useMutation({
      mutationFn: (alert: number) => dismissFailureAlert(printer, alert),
      onSuccess: accept,
    }),
  };
}
