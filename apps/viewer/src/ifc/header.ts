/**
 * Reads the IFC schema identifier from the STEP header, e.g. FILE_SCHEMA(('IFC4'));
 * Only the first bytes are inspected, so this is cheap even for very large files.
 */
export function readIfcSchema(bytes: Uint8Array, maxBytes = 64 * 1024): string | null {
  const head = new TextDecoder("latin1").decode(bytes.subarray(0, Math.min(bytes.length, maxBytes)));
  const m = /FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'/i.exec(head);
  return m ? m[1].toUpperCase() : null;
}

/** True when the bytes look like an ISO-10303-21 (STEP) text file, which plain IFC is. */
export function looksLikeIfcStep(bytes: Uint8Array): boolean {
  const head = new TextDecoder("latin1").decode(bytes.subarray(0, Math.min(bytes.length, 256)));
  return head.trimStart().toUpperCase().startsWith("ISO-10303-21");
}

/** True for ZIP containers (PK\x03\x04), e.g. .ifczip — not supported, but worth a clear message. */
export function looksLikeZip(bytes: Uint8Array): boolean {
  return bytes.length >= 4 && bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] === 0x03 && bytes[3] === 0x04;
}
