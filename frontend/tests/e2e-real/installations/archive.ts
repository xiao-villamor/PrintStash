import { constants, deflateRawSync, gunzipSync, gzipSync } from "node:zlib";

export type Archive = { name: string; bytes: Buffer };

const HEADER = 10;
const TRAILER = 8;

/** The stream decodes completely, but its stored CRC-32 belongs to other content. */
export function withWrongChecksum({ name, bytes }: Archive): Archive {
  const damaged = Buffer.from(bytes);
  damaged[damaged.length - TRAILER] ^= 0xff;
  return { name, bytes: damaged };
}

/** The transfer stopped part way through the compressed members. */
export function truncated({ name, bytes }: Archive): Archive {
  return { name, bytes: bytes.subarray(0, Math.floor(bytes.length / 2)) };
}

/** Every member is complete, but the closing CRC-32 and length never arrived. */
export function withoutTrailer({ name, bytes }: Archive): Archive {
  return { name, bytes: bytes.subarray(0, -TRAILER) };
}

/** The first half decodes, then a block of the reserved type 3 follows. */
export function withInvalidBlock({ name, bytes }: Archive): Archive {
  const tar = gunzipSync(bytes);
  const prefix = deflateRawSync(tar.subarray(0, Math.floor(tar.length / 2)), {
    finishFlush: constants.Z_SYNC_FLUSH,
  });
  const header = gzipSync("").subarray(0, HEADER);
  return { name, bytes: Buffer.concat([header, prefix, Buffer.alloc(64, 0x07)]) };
}

/** A sound gzip and tar whose stored `member` differs from what the manifest declares. */
export function withAlteredMember({ name, bytes }: Archive, member: Buffer): Archive {
  const tar = gunzipSync(bytes);
  const at = tar.indexOf(member);
  if (at < 0) throw new Error("The archive does not store this member");
  tar[at + member.length - 1] ^= 0x01;
  return { name, bytes: gzipSync(tar) };
}
