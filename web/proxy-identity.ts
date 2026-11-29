import { timingSafeEqual } from "node:crypto";

/**
 * The address the API should judge. Only the host gate (a listener published on this machine's
 * loopback and shared with nothing else) holds the gate secret, so only its traffic is this machine.
 * Anyone else is judged by the address they connected from.
 */
export function callerAddress(proof: string | undefined, peer: string, secret: string | undefined) {
  if (!secret || proof === undefined) return peer;
  const given = Buffer.from(proof);
  const wanted = Buffer.from(secret);
  // Characters are not bytes: a malformed proof must be refused, never thrown at.
  return given.length === wanted.length && timingSafeEqual(given, wanted) ? "127.0.0.1" : peer;
}
