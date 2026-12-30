{
  pkgs,
  py,
  orgCore,
}:
{
  config,
  packs,
  revs ? { },
  name ? "org-root",
}:
let
  inherit (pkgs) lib;
  packNames = builtins.sort builtins.lessThan (builtins.attrNames packs);
  packFlags = lib.concatMapStringsSep " " (
    pname: "--pack ${lib.escapeShellArg "${pname}=${packs.${pname}}"}"
  ) packNames;
  revNames = builtins.sort builtins.lessThan (builtins.attrNames revs);
  revFlags = lib.concatMapStringsSep " " (
    rname: "--rev ${lib.escapeShellArg "${rname}=${toString revs.${rname}}"}"
  ) revNames;
in
# Pure derivation: zero network access, NO patchShebangs on $out so CLI and Nix
# produce byte-for-byte identical org roots and org.lock.json (AF-03 / D16).
pkgs.runCommand name
  {
    nativeBuildInputs = [ py ];
  }
  ''
    python3 ${orgCore}/share/org-core/skills/workflow/scripts/org.py assemble \
      --config ${lib.escapeShellArg "${config}"} \
      --out "$TMPDIR/org-root" \
      ${packFlags} ${revFlags}
    cp -a "$TMPDIR/org-root" "$out"
  ''
