"""Generated-SQL escape hatch for questions no fixed plan shape can express.

`tabular_query_engine` answers questions by matching them to a small vocabulary of validated
shapes — an aggregate, a cohort contrast, a correlation. That vocabulary is safe and auditable
precisely because it is fixed, and every question outside it used to fall through to the prose
narrator, which reads a 68-row sample of a 151,244-row dataset and cannot say so in a way a reader
reliably notices. A fluent, well-formatted, sample-based answer is indistinguishable from a
computed one, which makes it worse than a refusal.

This module closes that gap the way a code interpreter does — by executing a real query over every
row — while giving up none of the tenancy or PHI guarantees the fixed shapes provide. The central
design decision is that **the model never writes the FROM clause**:

    WITH data AS (SELECT <safe projection> FROM structured_dataset_rows WHERE dataset_id = :ds)
    SELECT * FROM ( <the model's SELECT over `data`> ) AS _capped LIMIT 50

The model sees a table called `data` containing this dataset's rows and nothing else. Tenant
isolation, dataset scoping and PHI column exclusion are properties of the CTE the *system* builds,
so no failure of the model's judgement — and no prompt injection carried in the data — can widen
them. On top of that, `validate` rejects anything that is not a single bare SELECT over `data`,
and execution runs inside a READ ONLY transaction with a statement timeout, so a write is refused
by Postgres itself even if validation were somehow bypassed.

Deliberately NOT Python-in-a-container: for tabular analysis the long tail of unanswerable
questions is overwhelmingly SQL (ratios between metrics, percentile cohorts, multi-condition
counts, cross-tabs), and SQL buys that expressiveness inside an isolation boundary the database
already enforces, with no new runtime to sandbox, no egress story to write, and a query text that
can be logged verbatim for audit.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

from sqlalchemy import text

from app.core.phi_taxonomy import PhiClassification, is_safe_grouping_column

logger = logging.getLogger("hiva.core.dataset_sandbox")

SCOPE_RELATION = "data"
"""The only relation a generated query may read from. Named blandly on purpose — it carries no
hint that anything else exists to be reached for."""

SANDBOX_ROLE = "hiva_sandbox"
"""The least-privilege role every generated query executes as. It holds SELECT on exactly one
table and no others, so reaching another tenant's table is denied by absence of grant rather than
by a pattern in application code. Created by `scripts/sandbox_isolation.sql`."""

SCOPE_SETTING = "hiva.sandbox_dataset_id"
"""Row-level security on `structured_dataset_rows` matches only rows whose dataset_id equals this
session variable, so even a query that names the base table directly sees one dataset. Set by the
application BEFORE dropping into the sandbox role, which cannot change it — `set_config` is
revoked from that role, without which the policy is self-defeating."""

WORK_MEM = "32MB"
"""Bounds the memory any one sort or hash may take. `statement_timeout` does not: a query can
exhaust memory well inside eight seconds.

`temp_file_limit` would bound the disk a spill may occupy and is deliberately NOT set here — it is
superuser-only, so issuing it aborts the transaction and would have broken every sandbox query.
Found by testing (2026-08-13). It belongs on the login role, applied by a DBA:
`ALTER ROLE hiva_orchestrator_app SET temp_file_limit = '512MB';` — recorded in
`scripts/sandbox_isolation.sql` as a recommendation rather than applied here, because it affects
every connection the application makes, not only sandbox ones."""

STATEMENT_TIMEOUT_MS = 8_000
"""A generated query is a guess; it must not be able to occupy a connection indefinitely. Postgres
cancels it rather than this process waiting on it."""

MAX_RESULT_ROWS = 50
"""Applied by the system as an outer LIMIT, so it holds regardless of what the model wrote."""

MAX_SQL_LENGTH = 4_000
MAX_COLUMNS_IN_PROMPT = 80

_NUMERIC_RE = r"^-?\d+(\.\d+)?$"

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|vacuum|reindex|"
    r"cluster|comment|call|execute|prepare|deallocate|listen|notify|unlisten|lock|set|reset|"
    r"refresh|merge|into|returning|declare|fetch|move|close|discard|checkpoint|reassign|"
    r"security|do)\b",
    re.IGNORECASE,
)
"""Every keyword that could write, define, or change session state. `into` is here because
`SELECT ... INTO` creates a table; `set` because a generated `SET ROLE` would change who is
asking. Word-boundary anchored, so `OFFSET` and `SETTING` are unaffected."""

_FORBIDDEN_IDENTIFIERS = re.compile(
    r"\b(structured_dataset_rows|structured_datasets|structured_dataset_columns|"
    r"phi_token_vault|phi_tenant_keys|phi_column_classifications|conversations|messages|"
    r"memories|tenants|connections|capability_\w+|audit_events|activity_events|"
    r"dataset_semantic_interpretations|checkpoint\w*|alembic_version|"
    r"pg_\w+|information_schema|current_setting|current_user|session_user|dblink|"
    r"lo_import|lo_export|pg_read_file|pg_sleep)\b",
    re.IGNORECASE,
)
"""Named relations and functions, blocked by name as well as by the FROM-target allowlist below.
Two independent checks because this one also catches a table reached through a function call or a
schema-qualified path that the allowlist's grammar assumptions might not parse the same way."""

_COMMENT = re.compile(r"(--|/\*|\*/)")
"""Comments are rejected rather than stripped: their only use in a generated single-statement
query is to hide something from a reader, and nothing legitimate is lost by refusing them."""

_FROM_KEYWORD = re.compile(r"\b(?:from|join)\b", re.IGNORECASE)
_CLAUSE_END = re.compile(
    r"\b(?:where|group|order|having|limit|offset|union|intersect|except|window|fetch|on|using|"
    r"join|returning)\b",
    re.IGNORECASE,
)
_LEADING_NOISE = re.compile(r"^(?:lateral|only)\s+", re.IGNORECASE)
_RELATION = re.compile(r"^(\(|[a-zA-Z_\"][\w\".$]*)")


def relation_targets(sql: str) -> list[str]:
    """Every relation named in a FROM or JOIN clause, including comma-separated ones.

    The first version captured only the identifier immediately after FROM, so
    `SELECT * FROM data, workspaces` was read as reading `data` alone and passed validation — a
    cross-tenant read that the allowlist existed specifically to prevent. Found by attacking this
    function rather than by reasoning about it (2026-08-13).

    Not a SQL parser, and not pretending to be one: it walks each FROM/JOIN clause to the next
    clause keyword at paren depth zero and splits on top-level commas. `search_path` being empty
    at execution time is what actually guarantees an unqualified stray table cannot resolve; this
    check is the readable refusal in front of that guarantee, and catches the schema-qualified
    case an empty search_path does not."""
    targets: list[str] = []
    for keyword in _FROM_KEYWORD.finditer(sql):
        depth, end = 0, len(sql)
        i = keyword.end()
        while i < len(sql):
            char = sql[i]
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    end = i
                    break
                depth -= 1
            elif depth == 0:
                boundary = _CLAUSE_END.match(sql, i)
                if boundary and (i == 0 or not sql[i - 1].isalnum()):
                    end = i
                    break
            i += 1
        clause = sql[keyword.end(): end]

        depth, item, items = 0, [], []
        for char in clause:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            if char == "," and depth == 0:
                items.append("".join(item))
                item = []
            else:
                item.append(char)
        items.append("".join(item))

        for raw in items:
            stripped = _LEADING_NOISE.sub("", raw.strip())
            match = _RELATION.match(stripped)
            if match:
                targets.append(match.group(1))
    return targets


class SandboxRejection(Exception):
    """Validation failed. The message is written to be shown to the user, not just logged —
    a refusal that does not say what was refused teaches nobody anything."""


def safe_columns(columns, dataset) -> list:
    """The columns a generated query is allowed to see.

    Same authority the fixed shapes use (`is_safe_grouping_column`, plus provider identifiers
    which are already irreversible tokens at rest). A column that fails it is not merely excluded
    from grouping — it is absent from the projection entirely, so no generated query can select,
    filter on, or reveal it."""
    allowed = []
    for column in columns:
        classification = column.classification
        if classification == PhiClassification.PROVIDER_IDENTIFIER.value or is_safe_grouping_column(
            classification, column.transform_strategy
        ):
            allowed.append(column)
    return allowed


def build_scope_cte(dataset_id: uuid.UUID, columns) -> str:
    """The `data` relation: this dataset's rows, safe columns only, numerics already cast.

    Casting here rather than leaving it to the generated SQL is not a convenience — `row_data` is
    JSONB and every value arrives as text, so an un-guarded `::numeric` in a generated query would
    abort the whole statement on the first malformed value. The CASE guard yields NULL instead,
    which is what every aggregate in this codebase already does with an unparseable number."""
    projections = []
    for column in columns:
        name = column.column_name
        literal = name.replace("'", "''")
        quoted = '"' + name.replace('"', '""') + '"'
        if column.inferred_type in ("integer", "float"):
            projections.append(
                f"CASE WHEN row_data->>'{literal}' ~ '{_NUMERIC_RE}' "
                f"THEN (row_data->>'{literal}')::double precision END AS {quoted}"
            )
        else:
            projections.append(f"row_data->>'{literal}' AS {quoted}")
    return (
        f"WITH {SCOPE_RELATION} AS (SELECT "
        + ", ".join(projections)
        + " FROM public.structured_dataset_rows WHERE dataset_id = :dataset_id)"
    )


_ALIAS = re.compile(r"\bas\s+(\"[^\"]+\"|[a-zA-Z_]\w*)", re.IGNORECASE)


def validate(sql: str, *, forbidden_aliases: set[str] | None = None,
             extra_relations: set[str] | None = None) -> str:
    """Returns the cleaned statement, or raises `SandboxRejection` with a readable reason.

    Fails closed on everything it does not positively recognise. The checks are deliberately
    redundant with each other and with the READ ONLY transaction that executes the result: this is
    the boundary between a language model's output and a production database, and the cost of an
    over-strict rule here is a refusal, while the cost of a missed one is unbounded."""
    if not sql or not sql.strip():
        raise SandboxRejection("the generated query was empty")

    cleaned = sql.strip()
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()

    if len(cleaned) > MAX_SQL_LENGTH:
        raise SandboxRejection(f"the generated query exceeded {MAX_SQL_LENGTH} characters")
    if ";" in cleaned:
        raise SandboxRejection("the generated query contained more than one statement")
    if _COMMENT.search(cleaned):
        raise SandboxRejection("the generated query contained a comment")
    if not re.match(r"^select\b", cleaned, re.IGNORECASE):
        raise SandboxRejection("the generated query was not a plain SELECT")

    keyword = _FORBIDDEN_KEYWORDS.search(cleaned)
    if keyword:
        raise SandboxRejection(f"the generated query used the forbidden keyword {keyword.group(1).upper()!r}")

    identifier = _FORBIDDEN_IDENTIFIERS.search(cleaned)
    if identifier:
        raise SandboxRejection(f"the generated query referenced {identifier.group(1)!r}, which is out of scope")

    targets = relation_targets(cleaned)
    if not targets:
        raise SandboxRejection("the generated query read from no table")
    for target in targets:
        if target == "(":
            continue  # a subquery, whose own FROM targets are checked by this same loop
        allowed = {SCOPE_RELATION} | {r.lower() for r in (extra_relations or set())}
        if target.strip('"').lower() not in allowed:
            raise SandboxRejection(
                f"the generated query read from {target!r}; only "
                f"{', '.join('`' + a + '`' for a in sorted(allowed))} in scope"
            )

    # A column excluded from the projection must not reappear as a LABEL. Found live
    # (2026-08-12): asked to break cost down by `service_tier` — a protected column, correctly
    # absent from the scope — the model grouped by `radio_channel` and aliased it
    # `AS service_tier`. Every number was real and every row was mislabelled, which is the
    # dimension-substitution defect this codebase has already fixed twice on other paths,
    # reintroduced through generated SQL. Only the printed query revealed it.
    if forbidden_aliases:
        lowered = {name.lower() for name in forbidden_aliases}
        for alias in _ALIAS.findall(cleaned):
            if alias.strip('"').lower() in lowered:
                raise SandboxRejection(
                    f"the generated query labelled a result column {alias.strip(chr(34))!r}, "
                    "which is a protected column it is not allowed to report"
                )
    return cleaned


async def run(session, dataset_id: uuid.UUID, columns, generated_sql: str,
              *, forbidden_aliases: set[str] | None = None,
              extra_ctes: str = "", extra_relations: set[str] | None = None):
    """Execute a validated query READ ONLY, scoped, timed out and row-capped.

    The outer `SELECT * FROM (...) LIMIT` is applied by the system rather than requested of the
    model, so the cap holds even for a query that ignored every instruction it was given."""
    statement = validate(generated_sql, forbidden_aliases=forbidden_aliases,
                         extra_relations=extra_relations)
    scope = build_scope_cte(dataset_id, columns)
    if extra_ctes:
        # Saved variables are appended to the SAME WITH clause, after `data`, so each may build on
        # the scope and on any variable defined before it — the order they were saved in.
        scope = f"{scope}, {extra_ctes}"
    final = f"{scope} SELECT * FROM ({statement}) AS _capped LIMIT {MAX_RESULT_ROWS}"

    logger.info("Sandbox query on dataset %s: %s", dataset_id, statement)
    await session.execute(text("SET TRANSACTION READ ONLY"))
    # Structural, not textual. With an empty search_path an unqualified table name resolves to
    # nothing, so `FROM data, workspaces` fails inside Postgres regardless of what validation
    # missed — and `data` still resolves because a CTE is not a schema object. Added after a
    # comma-separated FROM item was found to slip past the allowlist below (2026-08-13).
    await session.execute(text("SET LOCAL search_path = ''"))
    await session.execute(text(f"SET LOCAL work_mem = '{WORK_MEM}'"))
    # Order matters and is load-bearing: the scope is set while still the application role, then
    # privileges are dropped. Reversed, the sandbox role would be setting its own scope.
    # `SELECT set_config(...)` rather than `SET LOCAL ... = :scope`: SET does not accept bind
    # parameters, so the parameterised form is a syntax error and the literal form would splice a
    # value into SQL. The application role retains EXECUTE on set_config; the sandbox role does
    # not, which is what stops a generated query rewriting its own scope.
    await session.execute(
        text("SELECT set_config(:key, :scope, true)"),
        {"key": SCOPE_SETTING, "scope": str(dataset_id)},
    )
    await session.execute(text(f"SET LOCAL ROLE {SANDBOX_ROLE}"))
    await session.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
    result = await session.execute(text(final), {"dataset_id": str(dataset_id)})
    return list(result.keys()), result.fetchall()


def summarize_error(exc: Exception) -> str:
    """The database's own complaint, trimmed to one readable line.

    Fed back to the model for its repair attempts and shown to the user if they all fail, so it
    has to be short and true. SQLAlchemy appends the full statement and a docs link after the real
    message; a first version took the LAST line and produced an empty string, because that line is
    "(Background on this error at: ...)" and the leading-parenthetical strip consumed all of it.
    The message is the FIRST line, once the driver's wrapper is removed."""
    lines = [ln.strip() for ln in str(exc).strip().splitlines() if ln.strip()]
    lines = [
        ln for ln in lines
        if not ln.startswith(("[SQL:", "[parameters:", "(Background on"))
    ]
    if not lines:
        return "unknown error"
    message = lines[0]
    message = re.sub(r"^\([\w.]+\)\s*", "", message)
    message = re.sub(r"<class '[^']+'>:\s*", "", message)
    return (message or "unknown error")[:240]


_SAFE_REASONS = (
    ("permission denied", "the query tried to reach something outside this dataset"),
    ("does not exist", "the query referred to a column or function that isn't available here"),
    ("syntax error", "the generated query wasn't valid SQL"),
    ("timeout", "the query took too long and was stopped"),
    ("canceling statement", "the query took too long and was stopped"),
    ("out of memory", "the query needed more memory than it is allowed"),
    ("division by zero", "the query divided by zero"),
    ("invalid input syntax", "a value could not be interpreted as a number"),
    ("aggregate function", "the query mixed aggregated and non-aggregated columns"),
    ("group by", "the query mixed aggregated and non-aggregated columns"),
)


def public_reason(detail: str) -> str:
    """What a USER is told when a query fails. Never the database's own words.

    A raw Postgres error is an oracle: `permission denied for table workspaces` confirms that
    table exists, `column "x" does not exist` probes the schema one name at a time, and both hand
    an attacker a free map. The full text still goes to the log and the audit row, where it is
    useful and not reachable by the person probing."""
    lowered = (detail or "").lower()
    for needle, message in _SAFE_REASONS:
        if needle in lowered:
            return message
    return "the generated query could not be run"


def format_result(question: str, statement: str, headers, rows) -> str:
    """Deterministic rendering. The query is shown, always.

    A generated query is the one answer in this system whose correctness a reader cannot take on
    trust from the shape of the output, because unlike a fixed plan shape nobody reviewed it in
    advance. Printing it is what makes the answer checkable rather than merely confident."""
    if not rows:
        return (
            f"Computed over every row in the dataset and the query returned no rows.\n\n"
            f"```sql\n{statement}\n```"
        )

    def cell(value):
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:,.6g}"
        return str(value)

    widths = [max(len(str(h)), *(len(cell(r[i])) for r in rows)) for i, h in enumerate(headers)]
    lines = ["| " + " | ".join(str(h).ljust(w) for h, w in zip(headers, widths)) + " |"]
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for row in rows:
        lines.append("| " + " | ".join(cell(row[i]).ljust(w) for i, w in enumerate(widths)) + " |")

    chart = ""
    if plottable(headers, rows):
        drawn = plot(headers, rows)
        if drawn:
            chart = "\n\n" + drawn

    capped = ""
    if len(rows) >= MAX_RESULT_ROWS:
        capped = f"\n\nShowing the first {MAX_RESULT_ROWS} rows; the query itself ran over every row."

    return (
        "**Computed over every row in the dataset** — this question didn't match a standard "
        "query shape, so the query below was generated for it and run read-only:\n\n"
        + "\n".join(lines)
        + chart
        + capped
        + f"\n\n```sql\n{statement}\n```\n"
        "Generated SQL, not a stored query shape — read it before relying on the numbers."
    )


def column_menu(columns) -> str:
    """The column list handed to the generating model, with types so it can aggregate correctly."""
    described = []
    for column in columns[:MAX_COLUMNS_IN_PROMPT]:
        kind = "number" if column.inferred_type in ("integer", "float") else column.inferred_type
        described.append(f'  "{column.column_name}" ({kind})')
    return "\n".join(described)


# ---------------------------------------------------------------------------
# Modelling — what SQL can actually fit
# ---------------------------------------------------------------------------

REGRESSION_FUNCTIONS = (
    "regr_slope", "regr_intercept", "regr_r2", "regr_count",
    "corr", "covar_samp", "stddev_samp", "percentile_cont", "percentile_disc",
    "ntile", "width_bucket", "var_samp",
)
"""Postgres fits an ordinary least-squares line natively — `regr_slope`, `regr_intercept` and
`regr_r2` are aggregate functions, not an extension. A single-predictor linear model is therefore
a plain SELECT, and so are quantile segmentation (`ntile`), histograms (`width_bucket`) and every
dispersion statistic. Listing them for the generating model is the whole of "can it model?" for
the linear case — the capability was always there, unmentioned."""

MAX_KMEANS_ITERATIONS = 25
MIN_KMEANS_ROWS = 20
MAX_KMEANS_K = 8


async def kmeans(session, scope_cte: str, dataset_id: uuid.UUID, columns: list[str], k: int):
    """One-dimensional or multi-dimensional k-means, iterated from Python, computed in SQL.

    Postgres has no clustering primitive, but k-means is only two operations — assign each row to
    its nearest centroid, then recompute each centroid as the mean of its members — and both are
    ordinary aggregate SQL. The loop lives here because a fixed point is reached by iterating, not
    by nesting; the DATA never leaves the database, and every statement is still a read.

    Centroids are passed back in as literal numbers each round, so no temporary table, no write,
    and no state on the connection — the same read-only posture as every other query this module
    runs."""
    if not columns or k < 2 or k > MAX_KMEANS_K:
        raise SandboxRejection(f"clustering needs 2–{MAX_KMEANS_K} clusters and at least one column")

    quoted = ['"' + c.replace('"', '""') + '"' for c in columns]
    where = " AND ".join(f"{q} IS NOT NULL" for q in quoted)
    params = {"dataset_id": str(dataset_id)}

    count = await session.scalar(
        text(f"{scope_cte} SELECT count(*) FROM {SCOPE_RELATION} WHERE {where}"), params
    )
    if count is None or count < MIN_KMEANS_ROWS:
        raise SandboxRejection(
            f"clustering needs at least {MIN_KMEANS_ROWS} rows with all of {', '.join(columns)} "
            f"present; this dataset has {count or 0}"
        )

    # Seed on quantiles rather than at random: the same data must cluster the same way twice, or
    # an analyst comparing two answers is comparing two seeds.
    seeds = []
    for i in range(k):
        q = (i + 0.5) / k
        row = (await session.execute(
            text(
                f"{scope_cte} SELECT "
                + ", ".join(
                    f"percentile_cont({q}) WITHIN GROUP (ORDER BY {c}) AS c{n}"
                    for n, c in enumerate(quoted)
                )
                + f" FROM {SCOPE_RELATION} WHERE {where}"
            ),
            params,
        )).first()
        seeds.append([float(v) for v in row])

    centroids = seeds
    for _ in range(MAX_KMEANS_ITERATIONS):
        distance = []
        for ci, centroid in enumerate(centroids):
            terms = " + ".join(
                f"power({q} - {value:.10g}, 2)" for q, value in zip(quoted, centroid)
            )
            distance.append(f"({terms}) AS d{ci}")
        least = f"LEAST({', '.join(f'd{j}' for j in range(len(centroids)))})"
        branches = " ".join(
            f"WHEN d{ci} = {least} THEN {ci}" for ci in range(len(centroids))
        )
        assign = (
            f"{scope_cte}, scored AS (SELECT {', '.join(quoted)}, {', '.join(distance)} "
            f"FROM {SCOPE_RELATION} WHERE {where}), "
            f"labelled AS (SELECT *, CASE {branches} END AS cluster FROM scored) "
            "SELECT cluster, count(*) AS n, "
            + ", ".join(f"avg({q}) AS m{n}" for n, q in enumerate(quoted))
            + " FROM labelled GROUP BY cluster ORDER BY cluster"
        )
        rows = (await session.execute(text(assign), params)).fetchall()
        moved = [[float(v) for v in row[2:]] for row in rows]
        if len(moved) != len(centroids):
            centroids = moved  # an empty cluster collapsed; continue with what survived
            continue
        shift = max(
            abs(a - b) for old, new in zip(centroids, moved) for a, b in zip(old, new)
        )
        centroids = moved
        if shift < 1e-9:
            break

    return centroids, [(int(r[0]), int(r[1]), [float(v) for v in r[2:]]) for r in rows]


def format_clusters(columns: list[str], members) -> str:
    total = sum(n for _, n, _ in members) or 1
    lines = [
        "| cluster | rows | share | " + " | ".join(f"mean {c}" for c in columns) + " |",
        "|" + "|".join(["---"] * (3 + len(columns))) + "|",
    ]
    for cluster, n, centre in sorted(members, key=lambda m: m[2][0]):
        lines.append(
            f"| {cluster} | {n} | {n / total:.0%} | "
            + " | ".join(f"{v:,.4g}" for v in centre)
            + " |"
        )
    return (
        f"**{len(members)} clusters on {', '.join(f'`{c}`' for c in columns)}** — k-means, "
        "seeded on quantiles so the same data clusters the same way every time, iterated to a "
        "fixed point with every step computed in SQL over all rows:\n\n"
        + "\n".join(lines)
        + "\n\nClusters describe how these rows group on the columns given, nothing more — the "
        "grouping is a description, not an explanation, and a different choice of columns gives a "
        "different and equally valid grouping."
    )


# ---------------------------------------------------------------------------
# Plotting — a chart that survives a text transport
# ---------------------------------------------------------------------------

PLOT_WIDTH = 42
MAX_PLOT_ROWS = 30
_BLOCKS = "▏▎▍▌▋▊▉█"


def plottable(headers, rows) -> bool:
    """A result is plottable when it is one label column and one numeric column — the shape a bar
    chart is actually about. Anything else is rendered as the table it is, because a chart of a
    result that isn't shaped like a chart is decoration."""
    if len(headers) != 2 or not rows or len(rows) > MAX_PLOT_ROWS:
        return False
    return all(isinstance(r[1], (int, float)) and not isinstance(r[1], bool) for r in rows if r[1] is not None)


def plot(headers, rows) -> str:
    """A horizontal bar chart in Unicode.

    Deliberately not SVG or a PNG: this answer travels as markdown over SSE to a terminal, a web
    chat and an API client, and a chart that renders in one of those and shows as a broken image
    in the others is worse than no chart. Eighth-blocks give sub-character resolution, so a bar is
    accurate to about a quarter of a percent of the axis — enough that the picture and the printed
    number never disagree.

    Bars are drawn from zero, and a negative axis gets its own note rather than a mirrored bar
    that reads as magnitude."""
    values = [float(r[1]) for r in rows if r[1] is not None]
    if not values:
        return ""
    top, bottom = max(values), min(values)
    label_width = min(28, max(len(str(r[0])) for r in rows))

    def label_of(row):
        text_label = str(row[0])
        if len(text_label) > label_width:
            return text_label[: label_width - 1] + "…"
        return text_label.ljust(label_width)

    def bar_of(length: float) -> str:
        whole = int(length)
        remainder = length - whole
        bar = "█" * whole
        if remainder > 0.06:
            bar += _BLOCKS[min(int(remainder * 8), 7)]
        return bar

    # Diverging data gets a zero-centred axis. A first draft scaled everything between the min and
    # the max, which drew the STRONGEST negative correlation as an empty bar and the weakest
    # positive as a full one — a picture that said the opposite of the numbers beside it.
    if bottom < 0:
        reach = max(abs(bottom), top)
        if reach <= 0:
            return ""
        half = PLOT_WIDTH // 2
        lines = []
        for row in rows:
            if row[1] is None:
                lines.append(f"{label_of(row)} {' ' * half}│ —")
                continue
            value = float(row[1])
            length = abs(value) / reach * half
            if value < 0:
                left = bar_of(length)
                lines.append(f"{label_of(row)} {left.rjust(half)}│{' ' * half} {value:,.6g}")
            else:
                lines.append(f"{label_of(row)} {' ' * half}│{bar_of(length).ljust(half)} {value:,.6g}")
        axis = f"{' ' * label_width} {'─' * half}┼{'─' * half}"
        scale = f"{' ' * label_width} {-reach:,.4g}{' ' * max(1, half - 6)}0{' ' * max(1, half - 6)}{reach:,.4g}"
        return (
            f"```\n{headers[0]} × {headers[1]}\n\n"
            + "\n".join(lines)
            + f"\n{axis}\n{scale}\n```"
            + "\n\nZero-centred: bars left of the line are negative, right are positive."
        )

    # All non-negative — a zero-baseline bar chart, which is the only honest baseline for
    # magnitudes.
    span = max(top, 0.0)
    if span <= 0:
        return ""
    lines = []
    for row in rows:
        if row[1] is None:
            lines.append(f"{label_of(row)} │ —")
            continue
        value = float(row[1])
        lines.append(f"{label_of(row)} │ {bar_of(value / span * PLOT_WIDTH)} {value:,.6g}")
    axis = f"{' ' * label_width} └{'─' * PLOT_WIDTH}"
    scale = f"{' ' * (label_width + 2)}0{' ' * max(1, PLOT_WIDTH - 8)}{span:,.4g}"
    return f"```\n{headers[0]} × {headers[1]}\n\n" + "\n".join(lines) + f"\n{axis}\n{scale}\n```"


# ---------------------------------------------------------------------------
# Operational controls
# ---------------------------------------------------------------------------

async def isolation_status(session) -> tuple[bool, str]:
    """Whether the database-level isolation this module depends on is actually installed.

    Checked before every execution and reported by health. The sandbox refuses to run without it,
    so a deployment that forgets `scripts/sandbox_isolation.sql` loses the feature rather than
    silently running generated SQL with the application's own full privileges."""
    role = await session.scalar(
        text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": SANDBOX_ROLE}
    )
    if not role:
        return False, f"role {SANDBOX_ROLE} does not exist"
    rls = await session.scalar(
        text("SELECT rowsecurity FROM pg_tables WHERE tablename = 'structured_dataset_rows'")
    )
    if not rls:
        return False, "row-level security is not enabled on structured_dataset_rows"
    policy = await session.scalar(
        text("SELECT 1 FROM pg_policies WHERE tablename = 'structured_dataset_rows' "
             "AND policyname = 'sandbox_one_dataset'")
    )
    if not policy:
        return False, "the sandbox_one_dataset policy is missing"
    unscoped = await session.scalar(
        text("SELECT has_function_privilege(:r, 'pg_catalog.set_config(text,text,boolean)', 'EXECUTE')"),
        {"r": SANDBOX_ROLE},
    )
    if unscoped:
        return False, f"{SANDBOX_ROLE} can still call set_config and rewrite its own scope"
    return True, "ok"


_CONTROL_TTL_SECONDS = 10
_control_cache: tuple[float, bool, str] | None = None


async def sandbox_enabled(session) -> tuple[bool, str]:
    """The kill switch, read from `sandbox_control` with a short TTL.

    A row rather than an environment variable, because several workers serve requests and a
    restart is a deploy. Ten seconds is short enough that flipping the switch stops execution
    while an incident is still being typed, and long enough that it costs nothing per question.

    Fails OPEN on a read error, deliberately: a transient database blip must not take a working
    feature down, and every other control here is enforced by the database itself rather than by
    this flag."""
    global _control_cache
    now = time.monotonic()
    if _control_cache and now - _control_cache[0] < _CONTROL_TTL_SECONDS:
        return _control_cache[1], _control_cache[2]
    try:
        row = (await session.execute(
            text("SELECT enabled, reason FROM sandbox_control WHERE id = 1")
        )).first()
        enabled = bool(row[0]) if row else True
        reason = (row[1] if row else "") or ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read sandbox_control (%r); leaving the sandbox enabled", exc)
        return True, ""
    _control_cache = (now, enabled, reason)
    return enabled, reason


def _reset_control_cache() -> None:
    """For tests and for an operator who wants the switch to take effect immediately."""
    global _control_cache
    _control_cache = None


async def record_execution(
    session, *, tenant_id, session_key, dataset_id, statement, outcome, reason="",
    rows_returned=None, duration_ms=None, isolation="enforced",
) -> None:
    """One audit row per attempt, including rejections — those are the security-relevant events.

    Stores the STATEMENT and never the RESULT: the statement is the security decision worth
    keeping, the result is the tenant's own data and keeping a copy of it here would create a
    second place for it to leak from."""
    try:
        await session.execute(
            text(
                "INSERT INTO sandbox_executions (execution_id, tenant_id, session_key, "
                "dataset_id, statement, outcome, reason, rows_returned, duration_ms, isolation) "
                "VALUES (:i, :t, :s, :d, :q, :o, :r, :n, :ms, :iso)"
            ),
            {
                "i": str(uuid.uuid4()),
                "t": str(tenant_id) if tenant_id else None,
                "s": (session_key or "")[:255] or None,
                "d": str(dataset_id) if dataset_id else None,
                "q": (statement or "")[:8000],
                "o": outcome,
                "r": (reason or "")[:2000],
                "n": rows_returned,
                "ms": duration_ms,
                "iso": isolation,
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001 — auditing must not break the request it audits
        logger.error("Failed to write sandbox audit row (%s): %r", outcome, exc)
