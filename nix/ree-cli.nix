# ----------------------------------------------------------------
# The REE executor closure: `ree` and everything it reaches.
#
# A definition module, not a flake package — it answers "what is the
# executor" once, and each consumer packages a slice of it:
# nix/provider-image.nix references closure+manifest from the image's own
# /nix/store, and nix/cli-bundle.nix copies the closure into a
# standalone mountable tree. Sharing one definition is the point: every
# delivery form of the executor is the same derivation.
#
# This is a reproducibility-sensitive surface — every REE executes
# through it. Keep the dependency list minimal.
# ----------------------------------------------------------------
{
  pkgs,
  buildRevision ? "development",
}:

let
  # Python runtime carrying only what `repo2ree_cli.cli` reaches at
  # import time. Keep this list minimal — adding deps here grows the
  # closure and bypasses the reproducibility surface we're trying to
  # keep small.
  #
  # The opentelemetry trio backs the executor's span relay: spans are
  # encoded (proto-common) and streamed over stderr for the supervisor to
  # forward. The executor never talks to a collector itself, so the OTLP
  # HTTP exporter and `requests` are deliberately absent — those stay
  # behind the host-side functions in repo2ree_telemetry.bootstrap and .relay.
  #
  # sigstore signs a sealed REE where its author runs `ree sign-ree`, often a
  # host the workbench bundle installed `ree` on. It is imported only then
  # (repo2ree_cli.signing), so no other command loads it; it links nixpkgs'
  # OpenSSL, not the OpenSSL 4 the cryptography wheels bundle.
  #
  # cryptography checks that a signature the REE is given is its
  # certificate key's (repo2ree_ree.signature), imported only then too.
  pythonPackages =
    ps: with ps; [
      click
      cryptography
      pydantic
      pyyaml
      opentelemetry-api
      opentelemetry-sdk
      opentelemetry-exporter-otlp-proto-common
      sigstore
    ];
  python = pkgs.python313.withPackages pythonPackages;

  # Filter to just the Python sources so unrelated repo files don't
  # invalidate the closure hash on every edit.
  cleanPySrc = import ./clean-py-src.nix { inherit pkgs; };

  srcs = {
    ree = cleanPySrc ../ree/src;
    protocol = cleanPySrc ../protocol/src;
    telemetry = cleanPySrc ../telemetry/src;
    authoring = cleanPySrc ../authoring/src;
    core = cleanPySrc ../core/src;
    executor = cleanPySrc ../cli/src;
  };

  # `ree` entrypoint script. Puts the source dirs on sys.path, not on
  # PYTHONPATH, which every script ree runs would inherit, and dispatches
  # through the executor's __main__.
  pythonPath = [
    srcs.ree
    srcs.protocol
    srcs.telemetry
    srcs.authoring
    srcs.core
    srcs.executor
  ];

  bin = pkgs.writeShellScriptBin "ree" ''
    export REPO2REE_BUILD_REVISION=${pkgs.lib.escapeShellArg buildRevision}
    exec ${python}/bin/python -c 'import runpy, sys; sys.path[:0] = sys.argv.pop(1).split(":"); runpy.run_module("repo2ree_cli", run_name="__main__", alter_sys=True)' \
      ${pkgs.lib.escapeShellArg (pkgs.lib.concatStringsSep ":" pythonPath)} "$@"
  '';

  # A static `sleep` for the bench keep-alive command, so an env image
  # needs no coreutils of its own to host a workbench.
  pause = pkgs.pkgsStatic.busybox;

  # Everything the injected executor needs at runtime, as a store-path
  # list consumers can copy or reference.
  closure = pkgs.closureInfo {
    rootPaths = [
      bin
      pause
    ];
  };

  # The provider-facing manifest: absolute in-container paths, so
  # provisioning never assumes anything about the env image's PATH.
  manifest = pkgs.runCommand "repo2ree-cli-manifest.json" { nativeBuildInputs = [ pkgs.jq ]; } ''
    jq -n \
      --arg cliPath "${bin}/bin/ree" \
      --arg pausePath "${pause}/bin/sleep" \
      '{schema_version: 1, cli_path: $cliPath, pause_path: $pausePath}' \
      > $out
  '';
in
{
  inherit
    python
    pythonPackages
    srcs
    pythonPath
    bin
    pause
    closure
    manifest
    ;
}
