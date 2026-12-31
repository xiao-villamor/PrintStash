const taskUploads = new Map<string, AbortController>();
const sessionTransfers = new Map<string, AbortController>();

export function taskUploadController(taskId: string): AbortController {
  const controller = taskUploads.get(taskId) ?? new AbortController();
  taskUploads.set(taskId, controller);
  return controller;
}

export function stopTaskUpload(taskId: string, reason: DOMException): void {
  taskUploads.get(taskId)?.abort(reason);
}

export function releaseTaskUpload(taskId: string): void {
  taskUploads.delete(taskId);
}

export function isTaskUploadRunning(taskId: string): boolean {
  return taskUploads.has(taskId);
}

export function registerArtifactTransfer(id: string, controller: AbortController): void {
  sessionTransfers.set(id, controller);
}

export function releaseArtifactTransfer(id: string, signal: AbortSignal | undefined): void {
  if (sessionTransfers.get(id)?.signal === signal) sessionTransfers.delete(id);
}

export function pauseArtifactUpload(id: string): boolean {
  const controller = sessionTransfers.get(id);
  if (!controller) return false;
  controller.abort(new DOMException("Upload paused", "AbortError"));
  sessionTransfers.delete(id);
  return true;
}

export function isArtifactUploadActive(id: string): boolean {
  return sessionTransfers.has(id);
}
