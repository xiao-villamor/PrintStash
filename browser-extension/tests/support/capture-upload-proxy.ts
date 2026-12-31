/** Forward to the real server, with one optional failure at the upload boundary. */
import { createServer, request } from "node:http";
import { once } from "node:events";

export async function captureUploadProxy(upstream: string) {
  const target = new URL(upstream);
  let uploadsUntilFailure: number | undefined;
  const uploads: { path: string; size: number }[] = [];
  const server = createServer((incoming, outgoing) => {
    const path = incoming.url ?? "/";
    if (incoming.method === "PUT" && path.startsWith("/api/v1/inbox/capture-upload-slots/")) {
      uploads.push({ path, size: Number(incoming.headers["content-length"]) });
      if (uploadsUntilFailure !== undefined && --uploadsUntilFailure === 0) {
        uploadsUntilFailure = undefined;
        incoming.resume();
        outgoing.writeHead(500, { "Content-Type": "application/json" });
        outgoing.end(JSON.stringify({ detail: "internal_server_error" }));
        return;
      }
    }
    const forwarded = request(
      {
        hostname: target.hostname,
        port: target.port,
        path,
        method: incoming.method,
        headers: incoming.headers,
      },
      (response) => {
        outgoing.writeHead(response.statusCode ?? 502, response.headers);
        response.pipe(outgoing);
      },
    );
    forwarded.on("error", (error) => outgoing.destroy(error));
    outgoing.on("close", () => forwarded.destroy());
    incoming.pipe(forwarded);
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Missing test proxy address");
  return {
    url: `http://127.0.0.1:${address.port}`,
    uploads,
    failUpload(ordinal: number) {
      uploadsUntilFailure = ordinal;
    },
    close() {
      server.closeAllConnections();
      return new Promise<void>((resolve, reject) =>
        server.close((error) => (error ? reject(error) : resolve())),
      );
    },
  };
}
