# ree-file-access-recorder (../file-access-recorder): records the files a step and all it starts
# open, change and run, without root. Static, so ree can copy it next to the workspace, as it does
# strace, for a launch that runs the script on a node without this store. Its tests run with
# `just test-recorder`, not here: the dev image copies no tests directory.
{ pkgs }:

let
  inherit (pkgs) lib;
  root = ../file-access-recorder;
in
pkgs.pkgsStatic.rustPlatform.buildRustPackage {
  pname = "ree-file-access-recorder";
  version = (lib.importTOML (root + "/Cargo.toml")).package.version;
  src = lib.fileset.toSource {
    inherit root;
    fileset = lib.fileset.unions [
      (root + "/Cargo.toml")
      (root + "/Cargo.lock")
      (root + "/src")
    ];
  };
  cargoLock.lockFile = root + "/Cargo.lock";
  doCheck = false;
  meta.mainProgram = "ree-file-access-recorder";
}
