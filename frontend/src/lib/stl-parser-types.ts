/** Transferable messages shared by the viewer and its isolated mesh worker. */

/** The bytes the viewer downloaded: an STL, or the server's compact viewer mesh. */
export type MeshFormat = "stl" | "viewer-mesh";

export interface StlParseRequest {
  format: MeshFormat;
  buffer: ArrayBuffer;
}

export type StlParseReply =
  | {
      state: "parsed";
      positions: Float32Array<ArrayBuffer>;
      normals: Float32Array<ArrayBuffer>;
      color?: string;
    }
  | { state: "failed"; reason: string };
