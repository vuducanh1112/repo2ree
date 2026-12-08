# Generated views and enforcement for the typed environment schema.

[group('Configuration')]
check-config:
    python -m scripts.config.check

[group('Configuration')]
export-config: && check-config
    python -m scripts.schemas write environment

[group('Configuration')]
show-config owner="all":
    python -m scripts.config.export --show {{ quote(owner) }}
