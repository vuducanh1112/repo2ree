from __future__ import annotations

from repo2ree_repoview.diagrams.schemas import SchemaGraph, drawing_path, schema_graphs
from repo2ree_repoview.overview.bundle import Bundle, Origin
from repo2ree_repoview.overview.exports import GeneratedSchema, SchemaName, Schemas
from repo2ree_repoview.overview.figures import DIAGRAMS, diagram_origin
from repo2ree_repoview.overview.html import Page, esc, link_card, prose, section, table
from repo2ree_repoview.overview.pages.environment import ENVIRONMENT_PAGE
from repo2ree_repoview.overview.schema_readers import Environment
from repo2ree_repoview.stamp import read_svg_stamp

SCHEMAS = "schemas"
GRAPHS = DIAGRAMS / "schemas"
SUBPAGES: dict[str, str] = {"environment": ENVIRONMENT_PAGE}


def graph_anchor(schema: SchemaName, entry: str) -> str:
    return f"graph-{schema}-{entry}"


def graph_link(schema: SchemaName, entry: str, text: str) -> str:
    return f'<a href="{SCHEMAS}.html#{esc(graph_anchor(schema, entry))}">{text}</a>'


def _path(schema: GeneratedSchema) -> str:
    code = f"<code>{esc(schema.path)}</code>"
    page = SUBPAGES.get(schema.name)
    return f'<a href="{page}.html">{code}</a>' if page else code


def _files(registry: Schemas) -> str:
    rows = [
        [
            _path(schema),
            prose(schema.summary),
            prose(schema.between),
            f"<code>{esc(schema.rendered_by)}</code>",
            f'<code title="sha256 {schema.digest}">{schema.digest[:12]}</code>',
        ]
        for schema in registry.schemas
        if schema.file.is_file()
    ]
    fixtures = [[f"<code>{esc(path)}</code>"] for path in registry.fixtures]
    return (
        "<h3 id='files'>Schema files</h3>"
        '<p class="lede">Each is rendered from the code that implements it and committed '
        "(<code>scripts/schemas.py</code>); <code>just check-schemas</code> fails when the code and a committed "
        "schema differ, so a change to an interface is a change to its schema.</p>"
        + table(["Schema", "Binds", "Between", "Rendered by", "sha256"], rows)
        + "<h3 id='fixtures'>Fixtures</h3>"
        '<p class="lede">Written by hand, and read by the tests that hold implementations to them.</p>'
        + table(["Fixture"], fixtures)
    )


def _graphs(bundle: Bundle, schema: SchemaGraph) -> str:
    drawn = []
    origin = ""
    for entry in schema.entries:
        path = drawing_path(GRAPHS, schema, entry)
        stamp = read_svg_stamp(path) if path.is_file() else None
        origin = origin or diagram_origin(bundle, stamp)
        relative = bundle.copy(
            path,
            f"diagrams/{path.relative_to(DIAGRAMS)}",
            Origin(kind="diagram", revision=stamp.revision if stamp else ""),
        )
        models = len(schema.reached(entry))
        title = f'{esc(entry.title)} <span class="muted">{models} model{"s" if models != 1 else ""}</span>'
        shown = (
            f'<div class="diagram"><a href="{esc(relative)}"><img src="{esc(relative)}" alt="{esc(entry.title)}" '
            'loading="lazy"></a></div>'
            if relative
            else '<p class="state-missing">Missing: run <code>just generate-schema-graphs</code>.</p>'
        )
        anchor = graph_anchor(schema.key, entry.slug)
        drawn.append(f'<details id="{esc(anchor)}"><summary>{title}</summary>{shown}</details>')
    return (
        f"<h3 id='graphs-{esc(schema.key)}'>{esc(schema.title)} <code>{esc(schema.path)}</code></h3>"
        f'<p class="muted">{len(schema.entries)} entry points. {origin}</p>' + "".join(drawn)
    )


def page_schemas(bundle: Bundle, registry: Schemas, environment: Environment) -> Page:
    drawn = schema_graphs(registry)
    index = " · ".join(f'<a href="#graphs-{esc(schema.key)}">{esc(schema.title)}</a>' for schema in drawn)
    lede = (
        "The schemas the repository commits, and each drawn from the entry points it names: a box for each "
        "model, its fields (<code>?</code> where one may be left out), and an edge to each model a field holds "
        "(<code>[*]</code> a list of it, <code>{*}</code> a map of it, <code>|</code> one of a union). The "
        'interfaces these schemas specify are on the <a href="interfaces.html">Interfaces</a> page.</p>'
        f'<p class="lede">Graphs: {index}'
    )
    cards = (
        '<div class="cards">'
        + link_card(
            ENVIRONMENT_PAGE,
            "Environment variables",
            f"{len(environment.variables)} variables",
            f"<code>{esc(environment.schema_path)}</code>",
        )
        + "</div>"
    )
    body = cards + _files(registry) + "".join(_graphs(bundle, schema) for schema in drawn)
    graphs = sum(len(schema.entries) for schema in drawn)
    teaser = f"{len(registry.schemas)} committed schemas, drawn as {graphs} graphs of their models"
    return Page(SCHEMAS, "Schemas", teaser, section(SCHEMAS, "Schemas", lede, body))
