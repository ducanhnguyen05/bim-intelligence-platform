/**
 * Which IFC entities a viewer should draw. Measured on AC20-FZK-Haus: ifc-lite also meshes
 * IfcOpeningElement (the void volumes cut from walls) and type objects' RepresentationMaps
 * (template geometry of IfcWallType etc.); IfcOpenShell and That Open draw neither.
 */
export function isRenderable(ifcType: string | undefined | null): boolean {
  if (!ifcType) return true;
  const t = ifcType.toUpperCase();
  if (t === "IFCOPENINGELEMENT" || t === "IFCOPENINGSTANDARDCASE" || t === "IFCVOIDINGFEATURE") return false;
  // Type objects (IfcWallType, IfcDoorStyle, ...) are templates, not placed instances.
  if (t.endsWith("TYPE") || t.endsWith("STYLE")) return false;
  return true;
}
