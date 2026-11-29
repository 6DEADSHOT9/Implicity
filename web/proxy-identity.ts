import { timingSafeEqual } from "node:crypto";

/**
 * The address the API should judge. Only the host gate (a listener published on this machine's
 * loopback and shared with nothing else) holds the gate secret, so only its traffic is this machine.
 * Anyone else is judged by the address they connected from.
 */
export function callerAddress(proof: string | undefined, peer: string, secret: string | undefined) {
  if (!secret || proof === undefined || proof.length !== secret.length) return peer;
  return timingSafeEqual(Buffer.from(proof), Buffer.from(secret)) ? "127.0.0.1" : peer;
}
