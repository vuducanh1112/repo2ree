# Static checks
#
# Checks below are read-only. Run `just format` to apply formatting, or
# `just fix` to apply safe lint fixes and then format the affected sources.
# The Python packages come from pyproject.toml (scripts/workspace.py), so a
# package added there is formatted, checked, and tested without a recipe of its own.

GUI_FORMAT_PATHS := "src tests scripts playwright.config.ts vite.config.mjs testArtifacts.cjs testArtifacts.d.cts"

[private]
_check-write-hint:
    @echo ">> checks are read-only; run 'just format' to format or 'just fix' to apply safe fixes"

# Apply Python, GUI, and Nix formatting.
[group('Formatting')]
format:
    ruff format scripts $(python scripts/workspace.py members) conftest.py
    cd gui && npx biome format --write {{ GUI_FORMAT_PATHS }}
    nix fmt

# Apply safe Python and GUI lint fixes, then normalize formatting.
[group('Formatting')]
fix: fix-no-code-comments && format
    ruff check --fix scripts $(python scripts/workspace.py members) conftest.py
    cd gui && npx biome check --write {{ GUI_FORMAT_PATHS }}

# Remove every comment and docstring from the Python and the GUI's sources, pragmas aside.
[group('Formatting')]
fix-no-code-comments:
    python scripts/no_code_comments.py --fix
    cd gui && npm run -s fix:no-code-comments

# Run tests for repository scripts.
[group('Script tests')]
test-scripts:
    pytest scripts/tests

# Statically check shell and Python scripts.
[group('Checks')]
check-scripts: _check-write-hint check-config
    @echo "Running shellcheck..."
    find scripts -name '*.sh' -exec shellcheck {} +
    @echo "Checking python scripts..."
    ruff check scripts conftest.py
    ruff format --check scripts conftest.py
    mypy scripts
    mypy conftest.py

# Check formatting and lint Nix sources without modifying them.
[group('Checks')]
check-nix: _check-write-hint
    @echo "Checking Nix formatting..."
    git ls-files -z --cached --others --exclude-standard -- '*.nix' | xargs -0 -r nixfmt --check
    @echo "Running statix..."
    statix check .
    @echo "Running deadnix..."
    git ls-files -z --cached --others --exclude-standard -- '*.nix' | xargs -0 -r deadnix --fail

# Require the Python and the GUI's sources to hold no comment or docstring but pragmas.
[group('Checks')]
check-no-code-comments: _check-write-hint
    python scripts/no_code_comments.py
    cd gui && npm run -s check:no-code-comments

# Run all GUI static checks.
[group('Checks')]
check-gui: _check-write-hint
    #!/usr/bin/env bash
    set -euo pipefail
    echo "Running GUI checks..."
    cd gui
    echo "Running TypeScript compiler (app)..."
    npx tsc -p tsconfig.app.json
    echo "Running TypeScript compiler (e2e)..."
    npx tsc -p tsconfig.e2e.json
    echo "Running Biome..."
    npx biome check {{ GUI_FORMAT_PATHS }}
    echo "Running knip..."
    npx knip
    echo "Checking functional-core effects..."
    npm run check:core-purity
    echo "Checking style architecture..."
    npm run check:style-architecture
    echo "Running dependency-cruiser..."
    npx depcruise src tests

# A package with import contracts of its own declares them in its pyproject.toml: the
# testbed and the views read what they test as processes and exports, the assurance
# packages stay independent of the product they judge.
# Static checks for workspace packages (e.g. `just check-package core assurance/checker`): ruff, mypy, and its own import contracts.
[group('Checks')]
check-package +packages: _check-write-hint
    #!/usr/bin/env bash
    set -euo pipefail
    for package in {{ packages }}; do
        echo "Running $package checks..."
        paths=("$package/src")
        if [[ -d "$package/tests" ]]; then paths+=("$package/tests"); fi
        if [[ -d "$package/suites" ]]; then paths+=("$package/suites"); fi
        ruff check "${paths[@]}"
        ruff format --check "${paths[@]}"
        mypy "${paths[@]}"
        if grep -q '^\[tool\.importlinter\]' "$package/pyproject.toml"; then
            lint-imports --config "$package/pyproject.toml"
        fi
    done

# Build every shipped Python closure from nix/closures.json, require it to be exactly uv.lock's, and import every module.
[group('Checks')]
check-closures: _check-write-hint _stage-nix-sources
    nix build --no-link .#closure-imports

# Check backend import-layer contracts.
[group('Checks')]
check-architecture: _check-write-hint
    @echo "Running import-linter..."
    lint-imports

# Run static checks for backend packages.
[group('Checks')]
check-backend: (check-package `python scripts/workspace.py backend`) check-architecture

# Static checks for the testbed and the repository views.
[group('Checks')]
check-tooling: (check-package `python scripts/workspace.py tooling`)

# Tests for the testbed and the repository views.
[group('Script tests')]
test-tooling:
    for package in $(python scripts/workspace.py tooling); do pytest "$package/tests"; done

# Static checks for the file access recorder: rustfmt and clippy, warnings refused.
[group('Checks')]
check-recorder: _check-write-hint
    cd file-access-recorder && cargo fmt --check && cargo clippy --locked --all-targets --all-features -- -D warnings

# Tests for the file access recorder, its records of real commands among them.
[group('Tests')]
test-recorder:
    cd file-access-recorder && cargo test --locked --all-features

# Run every static analysis check.
[group('Checks')]
check: check-docs check-no-code-comments check-scripts check-nix check-gui check-backend check-assurance check-tooling check-closures check-schemas check-rule-shape check-vocabulary check-recorder

# Run every container-free unit test suite.
[group('Tests')]
[parallel]
test-unit: test-scripts test-gui test-backend-unit test-assurance test-tooling test-recorder
