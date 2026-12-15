# ----------------------------------------------------------------
# Developer shell
#
# Tooling for working on repo2ree locally (GUI, CLI, k8s). This
# is intentionally separate from the shipped closures (./ree-cli.nix,
# ./tools.nix): edits here are routine and must never touch the
# reproducibility-sensitive surfaces.
#
# Two package sets, named as in flake.nix: `pkgs` is the pin the closures and
# images build from (nixpkgs), used here only for the toolchains whose version
# must match what ships; `devPkgs` (nixpkgs-dev) supplies every other tool.
#
# Enter with:   nix develop
# ----------------------------------------------------------------
{ pkgs, devPkgs }:

let
  # `just` that records how long each recipe of every run took, in logs/just/
  # (scripts/just_timing.py, run by the shipped Python, isolated). Outside a checkout
  # that holds the recorder, the real one runs unrecorded; completions and the man
  # page are the real one's.
  timedJust = devPkgs.writeShellScript "just" ''
    root=$(${devPkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null) || root=
    if [ -n "$root" ] && [ -f "$root/scripts/just_timing.py" ]; then
      exec ${pkgs.python313}/bin/python3 -I "$root/scripts/just_timing.py" ${devPkgs.just}/bin/just "$@"
    fi
    exec ${devPkgs.just}/bin/just "$@"
  '';
  just = devPkgs.symlinkJoin {
    name = "just-with-timings";
    paths = [ devPkgs.just ];
    postBuild = ''
      rm "$out/bin/just"
      ln -s ${timedJust} "$out/bin/just"
    '';
  };
in
devPkgs.mkShell {
  buildInputs = [
    # The Node the GUI image is built with, and the Python the shipped closures
    # run on; the venv is made from this interpreter (UV_PYTHON below).
    pkgs.nodejs_24
    pkgs.python313
    just
  ]
  ++ (with devPkgs; [

    # Essentials
    git
    git-lfs
    less
    vim
    docker-client
    ps
    # ssh and scp for the e2e machines (repo2ree_testbed machine); keys stay on
    # your own computer, which VS Code lets this shell sign with.
    openssh

    # Project
    uv
    # flock, which serializes .envrc's `npm ci` across direnv reloads that race
    util-linux
    kubectl

    # graphviz for generating graphs with dependency cruiser
    graphviz

    # Documentation: Vale lints prose, Lychee validates links and fragments,
    # and Zensical builds the public Markdown tree into a static website.
    vale
    lychee
    zensical
    typst

    # static analyser for shell scripts
    shellcheck

    # The tracing captures run under strace; the same static build ./tools.nix ships.
    pkgs.pkgsStatic.strace
    # The file access capture's recorder, the build ./tools.nix ships, and the toolchain that
    # builds it, for working on ../file-access-recorder.
    (import ./file-access-recorder.nix { inherit pkgs; })
    pkgs.cargo
    pkgs.rustc
    pkgs.clippy
    pkgs.rustfmt

    # Boots working environments as virtual machines: KVM where the host has it,
    # emulation otherwise, which is why every target is in, not only the host's.
    qemu

    # Runs the git hooks in .pre-commit-config.yaml; every hook there is a
    # local command, so this is a dispatcher, not a dependency of the code.
    # The hook nixpkgs' pre-commit installs runs it by its store path; .envrc
    # reinstalls the hook when that path is not this shell's.
    pre-commit

    # Cyclomatic complexity for the metrics reports.
    python313Packages.lizard

    # asciinema records the pure-API workbench walkthrough (testbed/suites/walkthrough/
    # api_walkthrough.py) as a terminal .cast; agg renders a .cast to a GIF, and
    # ffmpeg turns that GIF into an MP4 (`just render-cli-sessions`, for the CLI
    # showcases' recordings). The walkthrough itself is stdlib-only python — no
    # client dependency to add here.
    asciinema
    asciinema-agg
    ffmpeg-headless

    # nix formatting and linting. `nix fmt` remains the writing interface;
    # checks call nixfmt directly because treefmt has no non-writing mode.
    nixfmt
    statix
    deadnix

    # playwright browser drivers, because using nix and using playwright via npm does not work, since playwright
    # looks at default locations
    # fonts are important for the browsers to render properly
    playwright-driver.browsers
    fontconfig
    dejavu_fonts

  ]);

  shellHook = ''
    export UV_PYTHON=${pkgs.python313}/bin/python3.13
    export UV_PYTHON_DOWNLOADS=never

    # Python applications above (zensical, lizard) export their own
    # dependencies through PYTHONPATH, where the venv's interpreter would import
    # them ahead of uv.lock's: click, pygments, pyyaml, pytest. Their wrapped
    # executables carry their own paths, so the shell exports none.
    unset PYTHONPATH

    if [ -t 1 ]; then
      echo "❄️  Nix Shell Loaded"
      echo "Node: $(node -v) | uv: $(uv --version) | kubectl: $(kubectl version --client --short 2>/dev/null || kubectl version --client)"
      export PS1="\[\033[1;34m\][nix-shell]\[\033[0m\] \w $ " # custom the shell prompt
    fi

    export PLAYWRIGHT_BROWSERS_PATH=${devPkgs.playwright-driver.browsers}

    # The chromium revision directory is named for playwright's own build
    # number, which moves whenever playwright-driver does — it went 1200 ->
    # 1228 -> 1248 — and the directory under it names the platform
    # (chrome-headless-shell-linux-arm64 since 1.64; chrome-linux before), so a
    # hardcoded path silently points at nothing. Resolve it instead, and say so
    # loudly if the layout ever changes shape, because the alternative is every
    # browser suite failing on a path that looks plausible.
    __shell=(${devPkgs.playwright-driver.browsers}/chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell)
    if [ -x "''${__shell[0]}" ]; then
      export PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH="''${__shell[0]}"
    else
      echo "warning: no chromium_headless_shell under ${devPkgs.playwright-driver.browsers}" >&2
    fi
    unset __shell

    # Only Chromium can be pointed at another revision; ffmpeg, which records
    # video, is looked up under the revision @playwright/test was built for. So
    # gui's @playwright/test must be this playwright-driver's version, or every
    # recording suite fails (a nixpkgs-dev bump moved it to 1.64 under 1.59).
    __npm=$(${devPkgs.jq}/bin/jq -r '.packages["node_modules/@playwright/test"].version // empty' gui/package-lock.json 2>/dev/null)
    if [ -n "$__npm" ] && [ "$__npm" != "${devPkgs.playwright-driver.version}" ]; then
      echo "warning: gui pins @playwright/test $__npm, the dev shell's browsers are ${devPkgs.playwright-driver.version}; pin it to match" >&2
    fi
    unset __npm
    export FONTCONFIG_FILE=${devPkgs.makeFontsConf { fontDirectories = [ devPkgs.dejavu_fonts ]; }}
  '';
}
