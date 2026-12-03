// Writes corpus/manifest.json from corpus/files/*.ifc (symlinks, gitignored).
// The manifest is committed; the IFC files are not. sha256 lets anyone verify they test the same bytes.
// Usage: node corpus/make-manifest.mjs
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, realpathSync, statSync, writeFileSync, openSync, readSync, closeSync } from "node:fs";
import { basename } from "node:path";

// Where each file came from. Licenses are as stated by the source; "unknown" means not stated.
const SOURCES = {
  // Real project file from the original BIM-1 demo. Anonymised: the id and manifest carry no client-identifying
  // name, and the file itself is never committed or published.
  private_a_ifc2x3: { origin: "private project file (anonymised)", license: "private — never publish", private: true },
  samplehouse_ifc4: { origin: "BIM-1 original demo repo (Ifc4_SampleHouse.ifc)", license: "unknown — treat as private, never publish" },
  webifc_example_ifc2x3: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/example.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
  duplex_ifc2x3: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/duplex.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
  fzk_haus_ifc4: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/AC20-FZK-Haus.ifc (KIT)", license: "MPL-2.0 repository (file license not stated separately)" },
  digitalhub_ifc4: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/FM_ARC_DigitalHub.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
  schependomlaan_ifc2x3: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/schependomlaan.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
  issue098_large_ifc2x3: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/ISSUE_098_R8_F1_MAB_AR_M3_XX_XXX_MO_7000.IFC", license: "MPL-2.0 repository (file license not stated separately)" },
  viadotto_ifc4x3: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/Viadotto Acerno.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
  kit_road_ifc4x3rc2: { origin: "ThatOpen/engine_web-ifc tests/ifcfiles/public/KIT-Simple-Road-Test-Web-IFC4x3_RC2.ifc", license: "MPL-2.0 repository (file license not stated separately)" },
};

function header(path) {
  const fd = openSync(path, "r");
  const buf = Buffer.alloc(65536);
  const n = readSync(fd, buf, 0, buf.length, 0);
  closeSync(fd);
  const text = buf.subarray(0, n).toString("latin1");
  const schema = text.match(/FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'/i)?.[1] ?? null;
  // FILE_NAME(name, time_stamp, (author), (organization), preprocessor_version, originating_system, authorization)
  const fileName = text.match(/FILE_NAME\s*\(([\s\S]*?)\)\s*;/i)?.[1] ?? "";
  const strings = [...fileName.matchAll(/'((?:[^']|'')*)'/g)].map((m) => m[1]);
  return { schema, originatingSystem: strings.at(-2) || null, preprocessor: strings.at(-3) || null };
}

const files = readdirSync("corpus/files").filter((f) => /\.ifc$/i.test(f)).sort();
const entries = files.map((f) => {
  const path = `corpus/files/${f}`;
  const id = f.replace(/\.ifc$/i, "");
  const sha256 = createHash("sha256").update(readFileSync(path)).digest("hex");
  const source = SOURCES[id] ?? { origin: "unknown", license: "unknown" };
  return {
    id,
    // Private files: no original file name, it may identify the client.
    ...(source.private ? {} : { originalName: basename(realpathSync(path)) }),
    sizeBytes: statSync(path).size,
    sha256,
    ...header(path),
    ...source,
  };
});
writeFileSync("corpus/manifest.json", JSON.stringify({ note: "IFC files are not committed. Place them in corpus/files/<id>.ifc and verify sha256.", files: entries }, null, 1) + "\n");
console.table(entries.map(({ id, schema, sizeBytes, originatingSystem }) => ({ id, schema, mb: +(sizeBytes / 1e6).toFixed(1), originatingSystem })));
