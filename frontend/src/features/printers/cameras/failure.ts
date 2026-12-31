import { userMessage, type ApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";

/** Why a camera sent no image. A code never carries what the camera or its address said. */
export function cameraFailureText(failure: ApiError): string {
  const { code, status } = failure;
  if (status < 500 || !code.startsWith("camera_")) return userMessage(failure);
  switch (code) {
    case "camera_untrusted":
      return uiText("cameras.error.untrusted");
    case "camera_refused":
      return uiText("cameras.error.refused");
    case "camera_timeout":
      return uiText("cameras.error.timeout");
    case "camera_unreachable":
      return uiText("cameras.error.unreachable");
    case "camera_closed":
      return uiText("cameras.error.closed");
    case "camera_busy":
      return uiText("cameras.error.busy");
    default:
      return uiText("cameras.error.noImage");
  }
}
