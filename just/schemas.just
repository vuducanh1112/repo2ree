# Regenerate every committed schema: the API and its GUI TypeScript view, the command line, the REE document, the protocol, the behaviour events, the environment, and the exercise format.
[group('Schemas')]
generate-schemas: generate-api-types generate-cli-schema generate-ree-schema generate-protocol-schema generate-behaviour-schema export-config generate-exercise-schema

# Regenerate the committed OpenAPI schema.
[group('Schemas')]
generate-openapi:
    python -m scripts.schemas write openapi

# Regenerate the GUI TypeScript view of the OpenAPI schema.
[group('Schemas')]
generate-api-types: generate-openapi
    python -m scripts.schemas write openapi-types gui-vocabulary biome-naming

# Regenerate the committed REE document schema and the REE file tree (schemas/ree/layout.json).
[group('Schemas')]
generate-ree-schema:
    python -m scripts.schemas write ree-schema ree-layout

# Regenerate the committed command-line schema: every `ree` command, its options, stdin and outputs, as `ree schema` prints it.
[group('Schemas')]
generate-cli-schema:
    python -m scripts.schemas write cli-schema

# Regenerate the committed protocol schema: messages, per-operation outputs, and queries.
[group('Schemas')]
generate-protocol-schema:
    python -m scripts.schemas write protocol-schema

# Regenerate the published behaviour event schema (schemas/behaviour) from assurance/spec.
[group('Schemas')]
generate-behaviour-schema:
    python -m scripts.schemas write behaviour-schema

# Regenerate the committed exercise format: one replayable input to the domain (schemas/exercise).
[group('Schemas')]
generate-exercise-schema:
    python -m scripts.schemas write exercise-schema

# Require every schema to be what its code renders now, and schemas/ to hold only schemas and fixtures.
[group('Checks')]
check-schemas: _check-write-hint
    python -m scripts.schemas check

# Require every operation contract's rule to be early returns and one claim, so a line covered is a claim judged.
[group('Checks')]
check-rule-shape:
    python scripts/rule_shape.py

# Hold every set of names the repository spells to the operation catalogue, and find those nothing holds.
[group('Checks')]
check-vocabulary:
    python -m scripts.vocabulary check

# Draw the vocabulary graph as Mermaid.
[group('Schemas')]
vocabulary-graph:
    python -m scripts.vocabulary graph
