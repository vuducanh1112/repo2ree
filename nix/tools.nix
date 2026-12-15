# ----------------------------------------------------------------
# Handler tools the provider ships into benches.
#
# A definition module like ./ree-cli.nix, but for the tools core
# handlers and lifecycle scripts shell out to rather than the executor
# itself. Kept as a separate closure on purpose: the executor closure is
# the protocol-coupled reproducibility surface and must stay minimal,
# while tools have their own (faster) release cadence and couple to
# nothing — the manifest records exactly which build produced each
# artifact.
#
# Two consumption forms, both advertised through the manifest:
#   - per-tool absolute paths (``tools``) → REPO2REE_TOOL_<NAME> env,
#     for handlers that resolve explicitly (repo2ree_protocol.tools);
#   - a symlink-farm ``binDir`` → prepended to PATH by the *executor*
#     at startup (not by the container env, which would clobber the
#     image's own PATH), so lifecycle scripts calling bare ``git`` /
#     ``curl`` / ``tar`` work on images that ship none of them.
#
# A bench without the tools closure uses its own executables. Git is required
# to initialize an REE and capture its initial version.
# ----------------------------------------------------------------
{ pkgs }:

let
  # Tool name -> package + advertised binary. The name keys become the
  # REPO2REE_TOOL_<NAME> env vars the workbench sets on injected benches.
  toolPkgs = {
    # generate-sbom scans the workspace/runtime image natively. The environment
    # observations scan where a script runs too, inside an activation's
    # container among them: built without cgo, so it is static and ree can
    # copy it next to the workspace, as it does strace.
    syft = {
      pkg = pkgs.syft.overrideAttrs (old: {
        env = (old.env or { }) // {
          CGO_ENABLED = "0";
        };
      });
      bin = "syft";
    };
    # Source acquisition: acquire_source.sh clones/fetches/extracts.
    # These mirror the reproducer's prerequisites.
    # gitMinimal also supplies the plumbing used by core history captures.
    git = {
      pkg = pkgs.gitMinimal;
      bin = "git";
    };
    git-lfs = {
      pkg = pkgs.git-lfs;
      bin = "git-lfs";
    };
    curl = {
      pkg = pkgs.curl;
      bin = "curl";
    };
    unzip = {
      pkg = pkgs.unzip;
      bin = "unzip";
    };
    tar = {
      pkg = pkgs.gnutar;
      bin = "tar";
    };
    gzip = {
      pkg = pkgs.gzip;
      bin = "gzip";
    };
    zstd = {
      pkg = pkgs.zstd;
      bin = "zstd";
    };
    shellcheck = {
      pkg = pkgs.shellcheck;
      bin = "shellcheck";
    };
    # The tracing captures (processes, network, file access) wrap a run in
    # strace. Static, so ree can copy it next to the workspace for a launch
    # that runs the script on a node without this store.
    strace = {
      pkg = pkgs.pkgsStatic.strace;
      bin = "strace";
    };
    # The file access capture records with this where the kernel lets it (Linux 5.8 or later),
    # and with strace where it does not.
    ree-file-access-recorder = {
      pkg = import ./file-access-recorder.nix { inherit pkgs; };
      bin = "ree-file-access-recorder";
    };
  };

  frozenBoot = import ./frozen-boot.nix { inherit pkgs; };

  bins = pkgs.lib.mapAttrs (_name: t: "${t.pkg}/bin/${t.bin}") toolPkgs // frozenBoot.bins;

  # One PATH entry covering every tool, for the executor to prepend.
  binDir = pkgs.buildEnv {
    name = "repo2ree-tools-bin";
    paths = map (t: t.pkg) (builtins.attrValues toolPkgs);
    pathsToLink = [ "/bin" ];
  };

  caBundle = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
  # TLS roots for the https:// paths through git/curl on images that ship no
  # CA store. Under ree's own name: ree gives them to its own process and
  # tools, never to the scripts an author wrote, which keep the machine's.
  extraEnv = {
    REPO2REE_TOOLS_CA_BUNDLE = caBundle;
  };

  closure = pkgs.closureInfo {
    rootPaths = [
      binDir
      pkgs.cacert
    ]
    ++ frozenBoot.roots;
  };

  manifest = pkgs.runCommand "repo2ree-tools-manifest.json" { nativeBuildInputs = [ pkgs.jq ]; } ''
    jq -n \
      --argjson tools '${builtins.toJSON bins}' \
      --arg binDir "${binDir}/bin" \
      --argjson env '${builtins.toJSON extraEnv}' \
      '{schema_version: 1, tools: $tools, bin_dir: $binDir, env: $env}' \
      > $out
  '';
in
{
  inherit
    bins
    binDir
    closure
    extraEnv
    manifest
    ;
}
