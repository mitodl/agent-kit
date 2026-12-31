import os
import re
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from witan_core.config_file import load_toml as _load_toml_shared
from witan_core.config_file import resolve_config_path as _resolve_config_path
from witan_core.remote.config import RemoteConfig, resolve_remote_config
from witan_core.target_config import (
    local_project_path,
    match_target,
    match_target_at,
    named_target,
    parse_target_tables,
    to_list,
)

from . import repo as repo_module

_QUERIES_DIR = Path(__file__).parent.parent / "queries"
_DEFAULT_GRAPH_URI = Path.home() / ".local" / "share" / "witan" / "graph.omni"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "witan" / "config.toml"


class S3Credentials(NamedTuple):
    """The AWS profile/region ONE ``s3://`` store is addressed with.

    A pair rather than two loose arguments because a merge drives two stores at
    once, either of which may be a different bucket under a different profile
    — so "which credentials" is only ever meaningful attached to "which store".
    Empty means "whatever the environment already carries", the behaviour every
    non-S3 store has.
    """

    profile: str | None = None
    region: str | None = None


class Config(BaseModel):
    model_config = ConfigDict(frozen=True)

    graph_uri: str
    """Local path, s3://, or http(s):// URI pointing at the graph."""

    graph_name: str
    """omnigraph graph id addressed on a remote server (``--graph``). Selects one
    of the N graphs a single omnigraph-server serves; ignored for local/S3
    ``--store`` graphs. Env WITAN_MEMORY_GRAPH, default ``council``."""

    graph_token: str | None
    """Bearer token. Required when graph_uri is http(s)://. Unused for local/S3."""

    s3_profile: str | None
    """AWS CLI profile exported for an s3:// graph store."""

    s3_region: str | None
    """AWS region passed to omnigraph for an s3:// graph store."""

    @property
    def s3(self) -> S3Credentials:
        """This config's S3 credentials as the pair every store call takes."""
        return S3Credentials(self.s3_profile, self.s3_region)

    author: str
    """Attribution string written to Memory.author on every insert."""

    queries_dir: Path
    """Directory containing read.gq and mutations.gq."""

    agent: str
    """Default coding agent CLI to invoke (claude, pi, copilot, opencode, kilo)."""

    model: str | None
    """Default model passed through to the agent's --model flag."""

    target_name: str | None
    """Name of the matched [targets.<name>] section, or None for global defaults."""


class RankConfig(BaseModel):
    """Weights and decay for the composite memory re-rank (spec §7).

    Sourced from ``WITAN_RANK_*`` env vars (and the ``[rank]`` table in
    config.toml), defaulting to the constants below. Ranking is always on;
    these are tuning knobs, not a feature flag. Set every ``w_*`` to 0 to
    reproduce the raw BM25 order.
    """

    model_config = ConfigDict(frozen=True)

    w_bm25: float = 1.0
    w_recency: float = 0.3
    w_corrob: float = 0.2
    w_conf: float = 0.2
    half_life_days: float = Field(default=90.0, gt=0)
    default_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    penalty_superseded: float = 1.0
    penalty_contradicted: float = 0.25
    w_hop: float = 0.5
    """Per-hop distance penalty in graph-aware recall — seeds (hop 0) outrank
    expanded neighbours (hop ≥ 1)."""
    w_inferred_edge: float = Field(default=0.35, ge=0.0)
    """Extra distance charged for reaching a neighbour over an ``inferred``
    edge rather than an ``asserted`` one (schema.pg § Memory edge properties).

    Deliberately smaller than ``w_hop``: a guessed link at one hop should still
    outrank anything at two. ``0`` restores the uniform-hop behaviour recall had
    before edges carried confidence. Only edges written since then are stamped —
    an unstamped edge scores as ``asserted``, so this knob's effect grows as the
    graph is rewritten rather than landing all at once."""
    surface_min_content_score: float = Field(default=15.0, ge=0.0)
    """Raw BM25 score a memory's ``content`` must reach against a task's title for
    the memory to be shown unasked. See ``server._title_matches``."""
    surface_min_title_score: float = Field(default=10.0, ge=0.0)
    """The same floor for the memory's ``title``."""


_RANK_FIELDS = {
    "w_bm25": "WITAN_RANK_W_BM25",
    "w_recency": "WITAN_RANK_W_RECENCY",
    "w_corrob": "WITAN_RANK_W_CORROB",
    "w_conf": "WITAN_RANK_W_CONF",
    "half_life_days": "WITAN_RANK_HALFLIFE_DAYS",
    "default_confidence": "WITAN_RANK_DEFAULT_CONF",
    "penalty_superseded": "WITAN_RANK_PEN_SUPERSEDED",
    "penalty_contradicted": "WITAN_RANK_PEN_CONTRADICTED",
    "w_hop": "WITAN_RANK_W_HOP",
    "w_inferred_edge": "WITAN_RANK_W_INFERRED_EDGE",
    "surface_min_content_score": "WITAN_RANK_SURFACE_MIN_CONTENT",
    "surface_min_title_score": "WITAN_RANK_SURFACE_MIN_TITLE",
}


def _rank_config_error(exc: ValidationError, sources: dict[str, str]) -> ValueError:
    """Translate a RankConfig ValidationError into a source-attributed message."""
    err = exc.errors()[0]
    field = str(err["loc"][0])
    source = sources.get(field, field)
    if err["type"] in ("float_parsing", "float_type"):
        return ValueError(
            f"Invalid rank knob {source}={err['input']!r}: expected a number."
        )
    if field == "half_life_days" and err["type"] == "greater_than":
        return ValueError(f"Invalid rank knob {source}: half_life_days must be > 0.")
    if field == "default_confidence" and err["type"] in (
        "greater_than_equal",
        "less_than_equal",
    ):
        return ValueError(
            f"Invalid rank knob {source}: default_confidence must be between 0.0 and 1.0."
        )
    return ValueError(f"Invalid rank knob {source}: {err['msg']}")


def load_rank_config() -> RankConfig:
    """Resolve RankConfig from env > config.toml [rank] > constant defaults.

    Rejects values that would break ranking (non-positive half-life, confidence
    outside 0–1) so a misconfiguration fails loudly at startup rather than
    silently skewing or overflowing the score.
    """
    file_rank = _load_toml().get("rank", {})
    if not isinstance(file_rank, dict):
        raise ValueError("The 'rank' section in config must be a table.")  # noqa: TRY004 - config errors are ValueError

    raw: dict[str, object] = {}
    sources: dict[str, str] = {}
    for field, env_var in _RANK_FIELDS.items():
        value = os.environ.get(env_var)
        if value is not None:
            raw[field] = value
            sources[field] = env_var
        elif field in file_rank:
            raw[field] = file_rank[field]
            sources[field] = f"[rank].{field} in config.toml"

    try:
        return RankConfig(**raw)
    except ValidationError as exc:
        raise _rank_config_error(exc, sources) from exc


class IdentityConfig(BaseModel):
    """Keycloak JWT → omnigraph per-user actor mapping (ADR 0004).

    Sourced entirely from ``WITAN_OIDC_*``/``WITAN_ACTOR_TOKENS_FILE`` env
    vars — this is deployment/ops config for the shared ``streamable-http``
    service, not something an individual local user sets in config.toml.
    Unaffected by the stateless 2026-07-28 era (ADR-0009): the mapping reads
    the JWT on every request and never depended on session state.
    ``oidc_issuer`` unset means the deployed-auth path is disabled entirely
    (local ``stdio`` usage never sets it).
    """

    model_config = ConfigDict(frozen=True)

    oidc_issuer: str | None = None
    """Keycloak realm issuer URL, e.g. https://sso.example.org/realms/ol-platform-engineering."""

    oidc_audience: str | None = None
    """Expected JWT audience claim for this witan deployment. Required when
    oidc_issuer is set — an unchecked audience would accept a token minted
    for a different client."""

    oidc_resource_url: str | None = None
    """Public base URL this witan deployment is reachable at (e.g.
    https://witan.ol.mit.edu — no path). Required when oidc_issuer is set:
    it is what RemoteAuthProvider advertises as the protected resource in
    its RFC 9728 metadata (.well-known/oauth-protected-resource) and in the
    WWW-Authenticate header on a 401, so an MCP client can discover
    oidc_issuer's real authorization endpoint instead of guessing one on
    witan's own origin."""

    actor_tokens_file: str | None = None
    """Path to the {actor_id: token} JSON map — same artifact omnigraph-server
    reads via OMNIGRAPH_SERVER_BEARER_TOKENS_FILE. Required when oidc_issuer
    is set."""


def load_identity_config() -> IdentityConfig:
    """Resolve IdentityConfig from the WITAN_OIDC_* / WITAN_ACTOR_TOKENS_FILE env vars.

    Raises ValueError unless all four are set together, or none are — a
    half-configured deployment should fail loudly at startup rather than
    silently leave every request unauthenticated or unresolvable.
    ``oidc_audience`` is not optional here even though JWTVerifier itself
    treats a missing audience as "don't check": skipping audience validation
    would accept a token minted for a different client/application (a token
    substitution / confused-deputy risk), so witan requires it explicitly
    whenever OIDC is enabled at all.
    """
    issuer = os.environ.get("WITAN_OIDC_ISSUER")
    audience = os.environ.get("WITAN_OIDC_AUDIENCE")
    resource_url = os.environ.get("WITAN_OIDC_RESOURCE_URL")
    tokens_file = os.environ.get("WITAN_ACTOR_TOKENS_FILE")
    if not (bool(issuer) == bool(audience) == bool(resource_url) == bool(tokens_file)):
        raise ValueError(
            "WITAN_OIDC_ISSUER, WITAN_OIDC_AUDIENCE, WITAN_OIDC_RESOURCE_URL, "
            "and WITAN_ACTOR_TOKENS_FILE must be set together: "
            f"WITAN_OIDC_ISSUER={issuer!r}, WITAN_OIDC_AUDIENCE={audience!r}, "
            f"WITAN_OIDC_RESOURCE_URL={resource_url!r}, "
            f"WITAN_ACTOR_TOKENS_FILE={tokens_file!r}."
        )
    return IdentityConfig(
        oidc_issuer=issuer,
        oidc_audience=audience,
        oidc_resource_url=resource_url,
        actor_tokens_file=tokens_file,
    )


def ui_oidc_client_id() -> str | None:
    """The public Keycloak client the browser UI logs in with.

    Read separately from ``load_identity_config``'s four-way all-or-nothing
    check rather than added to it, because the two are not the same
    deployment decision: those four configure how witan AUTHENTICATES tool
    calls, and a deployment that serves no UI needs none of this. Requiring
    it there would break every existing deployment on upgrade.

    Its absence is therefore not an error at startup. It is an error only when
    something asks for the page, which ``ui_routes`` answers with a 503 naming
    the variable.
    """
    return os.environ.get("WITAN_UI_OIDC_CLIENT_ID") or None


def load_remote_config(
    target: str | None = None, *, project_path: Path | None = None
) -> RemoteConfig | None:
    """Resolve RemoteConfig from env > named target > global config.toml > default.

    Target selection mirrors ``load()``: ``target`` arg > ``WITAN_TARGET`` env
    var > auto-detect by repo/local checkout path (``match_paths`` >
    ``match_repos`` > ``match_hosts`` > ``match_orgs`` —
    ``witan_core.target_config.match_target``). A ``[targets.<name>]`` block
    can carry ``remote_url``/``oidc_issuer``/``oidc_client_id``/
    ``oidc_audience`` alongside its omnigraph ``server``/``graph``/``token``,
    so one target routes both the store and which deployed witan service the
    CLI talks to. witan-code's CLI reads the same keys off the same target
    (``witan_code.config.load_remote_config``) — the deployment mounts both
    tool surfaces on one endpoint.

    Returns ``None`` when no ``url`` is configured from any source
    (in-process mode). Raises ``ValueError`` if a URL is configured without an
    issuer — a remote endpoint the CLI can't authenticate to is useless, so
    fail loudly rather than fall through to the unauthenticated in-process
    path — or if an explicitly-requested target is not defined.
    """
    file_cfg = _load_toml()
    targets = _parse_targets(file_cfg)
    selected = _select_target(
        targets, target or os.environ.get("WITAN_TARGET"), project_path
    )

    return resolve_remote_config(file_cfg, selected)


ScanAction = Literal["block", "redact", "warn"]

# Least to most strict. `on_scanner_error` ("block" | "warn") ranks on it too.
_SCAN_ACTION_STRICTNESS = ("warn", "redact", "block")
"""What to do when a scanner flags content on the write path (ADR 0001 §D3).

- ``block``  — reject the write; the mutation never reaches the store.
- ``redact`` — replace the matched span with a placeholder, then proceed.
- ``warn``   — emit an audit event and store the content unchanged.
"""


class ScanConfig(BaseModel):
    """Write-path content-scanning policy (ADR 0001, amended).

    Sourced from ``WITAN_SCAN_*`` env vars and the ``[scan]`` table in
    config.toml, defaulting to the constants below. Ships **enabled** —
    opt-out (set ``WITAN_SCAN_ENABLED=false`` or ``[scan] enabled = false`` to
    turn it off).

    ``enabled_detectors``/``disabled_detectors``/``plugins``/``allowlist``/
    ``allowlist_hashes`` accept a TOML list or a comma-separated string
    (env-var ergonomics). An empty ``enabled_detectors`` means "every
    registered detector is active"; naming any detector switches to an
    explicit allowlist. ``disabled_detectors`` always wins over
    ``enabled_detectors``.
    """

    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    """Master switch. When False the write path is not scanned at all."""

    secret_action: ScanAction = "block"
    """Enforcement for ``secret`` findings. Fail-closed by default."""

    pii_action: ScanAction = "redact"
    """Enforcement for ``pii`` findings. Mask-and-proceed by default."""

    enabled_detectors: list[str] = Field(default_factory=list)
    disabled_detectors: list[str] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=list)
    """Dotted import paths of external scanners to load in addition to those
    discovered via the ``witan.scanners`` entry-point group."""

    allowlist: list[str] = Field(default_factory=list)
    """Regexes whose matches are downgraded to audit-only (false-positive
    suppression). Tested against each finding's own matched span with
    ``re.fullmatch`` — see ``witan/scan/allowlist.py``."""

    allowlist_hashes: list[str] = Field(default_factory=list)
    """Salted SHA-256 digests (hex) of specific approved values, downgraded to
    audit-only like ``allowlist`` but without ever putting the plaintext value
    in config. Requires ``allowlist_salt``; a digest is computed as
    ``sha256(allowlist_salt + matched_span).hexdigest()``. Normalized to
    lowercase at load time — ``hexdigest()`` is always lowercase, so an
    operator-typed uppercase digest would otherwise silently never match."""

    allowlist_salt: str = ""
    """Salt for ``allowlist_hashes``. Empty means the hash allowlist is
    inert — set a deployment-specific value before relying on it."""

    on_scanner_error: Literal["block", "warn"] = "block"
    """What to do when a scanner itself raises. Fail-closed by default so a
    broken detector cannot silently open the gate."""

    overlay: dict[str, dict[str, object]] = Field(default_factory=dict)
    """Per-repo enforcement overrides: ``{repo_uri: {field: value, ...}}``.
    Sourced *only* from ``[scan.overlay."<repo-uri>"]`` TOML tables —
    deliberately no ``WITAN_SCAN_*`` env-var form (ADR 0001 amendment,
    2026-07-09): scan policy must stay admin-owned, and env vars are exactly
    the surface a write's own process could control. Keys are canonicalized
    with :func:`_canonical_repo` (scheme, ``.git``/trailing-slash, casing) so
    a TOML key and the write's own ``repo`` param that refer to the same repo
    in different spellings still match — see :meth:`for_repo`. Validated
    eagerly by :func:`load_scan_config`; applied per write by
    :meth:`for_repo`, which only ever overrides enforcement fields (actions,
    detector allow/deny, allowlists, ``on_scanner_error``) — never
    ``overlay`` itself."""

    def for_repo(self, repo: str | None) -> "ScanConfig":
        """The effective policy for a write tagged with ``repo`` — the base
        config with any matching ``overlay`` table applied on top. No match
        (including ``repo=None``) returns ``self`` unchanged, so this is a
        no-op for every deployment that doesn't configure an overlay."""
        if not repo or not self.overlay:
            return self
        overrides = self.overlay.get(_canonical_repo(repo))
        if not overrides:
            return self
        return self.model_copy(update=overrides)

    def strictest(self) -> "ScanConfig":
        """The policy for a node no single repo owns, e.g. a Topic.

        Every field that decides whether a finding is kept is taken at its
        strictest across the base config and every overlay, each resolved
        through :meth:`for_repo`: the strictest action per category and for
        ``on_scanner_error``, and only the allowlist entries every policy
        shares (a hash entry only when every policy uses the same salt). One
        repo's overlay can therefore redact a name other repos share. No
        overlay returns ``self``. The detector set is not part of it, because
        the registry fixes that at construction for every write.
        """
        if not self.overlay:
            return self
        policies = [self, *(self.for_repo(repo) for repo in self.overlay)]
        hashes_shared = len({p.allowlist_salt for p in policies}) == 1

        def strictest_action(field: str) -> str:
            return max(
                (getattr(p, field) for p in policies),
                key=_SCAN_ACTION_STRICTNESS.index,
            )

        def shared(field: str) -> list[str]:
            return [
                item
                for item in getattr(self, field)
                if all(item in getattr(p, field) for p in policies)
            ]

        return self.model_copy(
            update={
                "secret_action": strictest_action("secret_action"),
                "pii_action": strictest_action("pii_action"),
                "on_scanner_error": strictest_action("on_scanner_error"),
                "allowlist": shared("allowlist"),
                "allowlist_hashes": shared("allowlist_hashes") if hashes_shared else [],
            }
        )

    @field_validator(
        "enabled_detectors",
        "disabled_detectors",
        "plugins",
        "allowlist",
        "allowlist_hashes",
        mode="before",
    )
    @classmethod
    def _split_list(cls, v: object) -> list[str]:
        """Accept a TOML list or a comma-separated string (for env vars).

        Items are stripped and blanks dropped in both cases, so a stray space in
        a plugin path (from either source) can't become an unimportable entry.
        """
        items = v.split(",") if isinstance(v, str) else to_list(v)
        return [s.strip() for s in items if s.strip()]

    @field_validator("allowlist")
    @classmethod
    def _validate_allowlist_regexes(cls, v: list[str]) -> list[str]:
        """Fail loudly at load time for a bad pattern — matches the ADR's
        "misconfigured policy fails loudly" invariant, and means
        :func:`witan.scan.allowlist.compile_allowlist` never has to."""
        for pattern in v:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid allowlist regex {pattern!r}: {exc}") from exc
        return v

    @field_validator("allowlist_hashes")
    @classmethod
    def _normalize_hashes(cls, v: list[str]) -> list[str]:
        """``hashlib.sha256(...).hexdigest()`` is always lowercase; normalize
        so an operator-typed uppercase digest still matches."""
        return [h.lower() for h in v]

    @field_validator("overlay")
    @classmethod
    def _normalize_overlay_keys(
        cls, v: dict[str, dict[str, object]]
    ) -> dict[str, dict[str, object]]:
        normalized: dict[str, dict[str, object]] = {}
        for key, overrides in v.items():
            if not key:
                raise ValueError("[scan.overlay] repo key must not be empty.")
            normalized[_canonical_repo(key)] = overrides
        return normalized


def _canonical_repo(value: str) -> str:
    """Canonicalize a repo string for ``[scan.overlay]`` matching.

    A superset of :func:`witan.repo.normalise` (scheme, ``.git`` suffix,
    trailing slash): also folds a schemeless ``host/org/repo`` form to the
    same shape ``normalise`` alone would leave untouched (its regexes require
    an explicit scheme or an SSH ``user@host:`` prefix to recognize input),
    and lowercases the result. Scoped to this module deliberately — the
    shared ``witan.repo`` canonicalizer preserves case for its other callers'
    exact-match graph joins; scan-overlay matching has no such join to keep
    consistent with, and GitHub repo paths are themselves case-insensitive.
    """
    if "://" not in value and "@" not in value:
        value = f"https://{value}"
    return repo_module.normalise(value).lower()


_SCAN_FIELDS = {
    "enabled": "WITAN_SCAN_ENABLED",
    "secret_action": "WITAN_SCAN_SECRET_ACTION",
    "pii_action": "WITAN_SCAN_PII_ACTION",
    "enabled_detectors": "WITAN_SCAN_ENABLED_DETECTORS",
    "disabled_detectors": "WITAN_SCAN_DISABLED_DETECTORS",
    "plugins": "WITAN_SCAN_PLUGINS",
    "allowlist": "WITAN_SCAN_ALLOWLIST",
    "allowlist_hashes": "WITAN_SCAN_ALLOWLIST_HASHES",
    "allowlist_salt": "WITAN_SCAN_ALLOWLIST_SALT",
    "on_scanner_error": "WITAN_SCAN_ON_ERROR",
}


def _scan_config_error(exc: ValidationError, sources: dict[str, str]) -> ValueError:
    """Translate a ScanConfig ValidationError into a source-attributed message."""
    err = exc.errors()[0]
    field = str(err["loc"][0])
    source = sources.get(field, field)
    if err["type"] in ("bool_parsing", "bool_type"):
        return ValueError(
            f"Invalid scan setting {source}={err['input']!r}: expected a boolean."
        )
    if err["type"] == "literal_error":
        allowed = (
            "block, warn" if field == "on_scanner_error" else "block, redact, warn"
        )
        return ValueError(
            f"Invalid scan setting {source}={err['input']!r}: expected one of {allowed}."
        )
    return ValueError(f"Invalid scan setting {source}: {err['msg']}")


def _validate_overlay(base: dict[str, object], overlay: dict[str, object]) -> None:
    """Fail loudly at load time if a ``[scan.overlay.<repo>]`` table names an
    unknown setting or produces an invalid config — surfacing that on the
    first write to the repo, deep inside ``WriteGuard``, would be far harder
    to diagnose."""
    known = set(ScanConfig.model_fields) - {"overlay"}
    for repo, overrides in overlay.items():
        if not isinstance(overrides, dict):
            raise ValueError(f"[scan.overlay.{repo!r}] must be a table.")  # noqa: TRY004 - config errors are ValueError
        bad = set(overrides) - known
        if bad:
            raise ValueError(
                f"[scan.overlay.{repo!r}] has unknown setting(s): "
                f"{', '.join(sorted(bad))}."
            )
        try:
            ScanConfig(**{**base, **overrides})
        except ValidationError as exc:
            raise ValueError(f"[scan.overlay.{repo!r}] is invalid: {exc}") from exc


def load_scan_config() -> ScanConfig:
    """Resolve ScanConfig from env > config.toml [scan] > constant defaults.

    Rejects unknown enforcement actions and non-boolean enable flags so a
    misconfigured policy fails loudly at startup rather than silently letting
    writes through unscanned. ``[scan.overlay]`` (per-repo overrides, see
    ``ScanConfig.for_repo``) has no env-var form and is read from TOML only.
    """
    file_scan = _load_toml().get("scan", {})
    if not isinstance(file_scan, dict):
        raise ValueError("The 'scan' section in config must be a table.")  # noqa: TRY004 - config errors are ValueError
    overlay = file_scan.get("overlay", {})
    if not isinstance(overlay, dict):
        raise ValueError("[scan.overlay] must be a table of repo -> settings.")  # noqa: TRY004 - config errors are ValueError

    raw: dict[str, object] = {}
    sources: dict[str, str] = {}
    for field, env_var in _SCAN_FIELDS.items():
        value = os.environ.get(env_var)
        if value is not None:
            raw[field] = value
            sources[field] = env_var
        elif field in file_scan:
            raw[field] = file_scan[field]
            sources[field] = f"[scan].{field} in config.toml"

    if overlay:
        _validate_overlay(raw, overlay)
        raw["overlay"] = overlay

    try:
        return ScanConfig(**raw)
    except ValidationError as exc:
        raise _scan_config_error(exc, sources) from exc


class ScreenConfig(BaseModel):
    """Which prompt-injection classifier screens record text at write time.

    ``provider`` names a classifier factory: an entry point in the
    ``witan.classifiers`` group, or a ``module.path:Attr`` dotted path. witan
    ships none, so screening is off until a deployment installs a provider
    package and names it here, with the ``model`` that provider should call.
    The provider reads its own credentials (an API key from its environment);
    none of them belong in this table.

    Server-side policy, like :class:`ScanConfig`: loaded once at server import
    from the process's own environment and ``config.toml``, and no tool
    accepts a parameter that reaches it.
    """

    model_config = ConfigDict(frozen=True)

    provider: str | None = None
    model: str | None = None

    @field_validator("provider", "model", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


def load_screen_config() -> ScreenConfig:
    """Resolve ScreenConfig from ``WITAN_SCREEN_PROVIDER``/``WITAN_SCREEN_MODEL``
    > the ``[screen]`` table in config.toml > unset.

    A provider without a model is refused at startup: every hosted classifier
    needs one, and a provider silently picking its own would make the stored
    classifier version say less than it should.
    """
    file_screen = _load_toml().get("screen", {})
    if not isinstance(file_screen, dict):
        raise ValueError("The 'screen' section in config must be a table.")  # noqa: TRY004 - config errors are ValueError
    raw: dict[str, object] = {}
    for field in ("provider", "model"):
        env_var = f"WITAN_SCREEN_{field.upper()}"
        value = os.environ.get(env_var)
        if value is not None:
            raw[field] = value
        elif field in file_screen:
            raw[field] = file_screen[field]
    config = ScreenConfig(**raw)
    if config.provider and not config.model:
        raise ValueError(
            f"Screening provider {config.provider!r} is set without a model: set "
            "WITAN_SCREEN_MODEL or [screen].model in config.toml."
        )
    return config


CLAIM_LEASE_ENV_VAR = "WITAN_CLAIM_LEASE_SECONDS"


class ClaimConfig(BaseModel):
    """How long a ``task_claim`` lease lasts before the task is reclaimable.

    Server-side policy, like :class:`ScreenConfig`: the process that decides
    readiness reads it from its own environment and ``config.toml``. A granted
    claim reports it as ``lease_seconds``, so a client that renews leases
    derives its schedule from the server's value, and changing it on the
    server needs no client change.
    """

    model_config = ConfigDict(frozen=True)

    lease_seconds: int = Field(default=3600, gt=0)

    @field_validator("lease_seconds", mode="before")
    @classmethod
    def _bool_is_not_a_length(cls, value: object) -> object:
        # Lax int parsing reads a TOML `true` as 1, a one-second lease.
        if isinstance(value, bool):
            raise ValueError("a boolean is not a number of seconds")  # noqa: TRY004 - pydantic validators raise ValueError
        return value


def load_claim_config() -> ClaimConfig:
    """Resolve ClaimConfig from ``WITAN_CLAIM_LEASE_SECONDS`` > the ``[claims]``
    table in config.toml > the 3600s default.

    A lease that is not a positive whole number of seconds is refused, because
    zero or a negative value makes every claim expire the moment it is taken.
    """
    file_claims = _load_toml().get("claims", {})
    if not isinstance(file_claims, dict):
        raise ValueError("The 'claims' section in config must be a table.")  # noqa: TRY004 - config errors are ValueError
    value: object = os.environ.get(CLAIM_LEASE_ENV_VAR)
    source = CLAIM_LEASE_ENV_VAR
    if value is None:
        if "lease_seconds" not in file_claims:
            return ClaimConfig()
        value = file_claims["lease_seconds"]
        source = "[claims].lease_seconds in config.toml"
    try:
        return ClaimConfig(lease_seconds=value)
    except ValidationError as exc:
        raise ValueError(
            f"Invalid claim lease {source}={value!r}: expected a whole number of "
            "seconds greater than 0."
        ) from exc


class TrackerConfig(BaseModel):
    """One ``[trackers.<name>]`` table, as far as linking a URL reads it.

    Other keys (ADR 0014, "Configuration") are ignored.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    provider: str
    repos: list[str]
    """``owner/repo`` names whose items this tracker syncs."""


def load_tracker_configs() -> list[TrackerConfig]:
    """The ``[trackers.<name>]`` tables in config.toml, in file order."""
    tables = _load_toml().get("trackers", {})
    if not isinstance(tables, dict):
        raise ValueError("The 'trackers' section in config must be a table.")  # noqa: TRY004 - config errors are ValueError
    trackers = []
    for name, table in tables.items():
        try:
            trackers.append(TrackerConfig.model_validate({**table, "name": name}))
        except (TypeError, ValidationError) as exc:
            raise ValueError(
                f"Invalid [trackers.{name}] in config.toml: {exc}"
            ) from exc
    return trackers


def default_config_toml() -> str:
    """Render a starter ``config.toml``: every optional setting present,
    commented out, shown at its actual current default (pulled from
    :class:`RankConfig`/:class:`ScanConfig` so this can't drift from the real
    defaults). Written by ``witan setup``; never overwrites an existing file.
    """
    rank = RankConfig()
    scan = ScanConfig()
    claims = ClaimConfig()
    return f"""\
# witan configuration.
#
# Every setting below is optional, shown commented-out at its current
# default. Uncomment and edit to override. Resolution order (highest to
# lowest precedence): environment variable > this file > built-in default.
# See mcp/servers/witan/README.md and docs/write-path-scanning.md for the
# full reference.

# Attribution written to every graph node you create.
# Env: WITAN_AUTHOR (falls back to `git config user.name`, then $USER).
# author = "Your Name"

# Graph store location: a local path, s3://, or http(s):// URI.
# Env: WITAN_MEMORY_URI (default: ~/.local/share/witan/graph.omni)
# server = "~/.local/share/witan/graph.omni"

# Graph id addressed on an http(s):// omnigraph-server (one server serves many
# graphs). Ignored for local/s3 stores. Env: WITAN_MEMORY_GRAPH (default: council)
# graph = "council"

# Bearer token, required only for an http(s):// server.
# Env: WITAN_MEMORY_TOKEN
# token = "..."

# AWS CLI profile and optional region used only for an s3:// graph store.
# Witan runs `aws configure export-credentials` for the profile before each
# omnigraph subprocess, so SSO, role, credential_process, and static profiles
# work without a wrapper script or credentials stored in this file.
# Env: WITAN_S3_PROFILE / WITAN_S3_REGION
# s3_profile = "personal"
# s3_region = "us-east-1"

# Default coding agent CLI for `witan run`: claude | pi | copilot | opencode | kilo
# Env: WITAN_AGENT
# agent = "claude"

# Default --model passed to the agent by `witan run`.
# Env: WITAN_MODEL
# model = "claude-opus-4-8"

# ── Named targets ────────────────────────────────────────────────────────────
# `witan target add <name> --remote-url … --oidc-issuer …` writes these blocks
# for you (and checks the issuer before writing); `witan target list` / `witan
# target remove <name>` manage them. The hand-written form below still works.
#
# Route different repos/orgs/checkouts at different stores (e.g. work vs.
# personal). The first target whose match_paths/match_repos/match_hosts/
# match_orgs matches the current repo or local checkout wins; see the
# `load()` docstring in witan/config.py for the full precedence rules.
# witan-code reads this same file, so a target can also carry `code_dir`. A
# target can also carry remote_url/oidc_issuer/oidc_client_id/oidc_audience
# to point the CLI at a deployed witan service instead of running in-process
# (see witan_core.remote.config.RemoteConfig, ADR 0005). Those four keys route
# BOTH CLIs' READS — `witan` and `witan-code` — since the deployment serves
# both tool surfaces on one endpoint.
#
# Where witan-code WRITES is a separate question, answered by code_transport:
# "mcp" writes indexed branches to the cluster through that same endpoint,
# "direct" addresses code_server (in-cluster writers only), and the default is
# "direct" — so a deployed target without this key indexes to a directory on
# this machine, which nothing reports as a failure. `witan target add
# --remote-url` writes code_transport = "mcp" for you.
#
# [targets.work]
# server = "http://witan.internal:8080"
# graph = "council"
# token = "..."
# s3_profile = "personal"     # used only when server starts with s3://
# s3_region = "us-east-1"
# author = "Your Name <you@corp.com>"
# agent = "claude"
# match_orgs = ["myorg"]
#
# [targets.personal]
# server = "~/.local/share/witan-personal/graph.omni"
# match_repos = ["github.com/you/dotfiles"]
# match_paths = ["~/code/personal"]
#
# [targets.hosted]
# remote_url = "https://witan.example.org/mcp"
# oidc_issuer = "https://sso.example.org/realms/ol-platform-engineering"
# match_orgs = ["ol-platform-engineering"]

# ── [rank] — memory search re-ranking ───────────────────────────────────────
# Ranking is always on; these are tuning knobs, not a feature flag. Set every
# w_* to 0 to reproduce the raw BM25 order.
[rank]
# w_bm25 = {rank.w_bm25}
# w_recency = {rank.w_recency}
# w_corrob = {rank.w_corrob}
# w_conf = {rank.w_conf}
# half_life_days = {rank.half_life_days}
# default_confidence = {rank.default_confidence}
# penalty_superseded = {rank.penalty_superseded}
# penalty_contradicted = {rank.penalty_contradicted}
# w_hop = {rank.w_hop}
# w_inferred_edge = {rank.w_inferred_edge}
# surface_min_content_score = {rank.surface_min_content_score}
# surface_min_title_score = {rank.surface_min_title_score}

# ── [scan] — write-path secret/PII scanning (ADR 0001) ──────────────────────
# Enabled by default (opt-out) — set enabled = false below to turn it off.
# See docs/write-path-scanning.md for the full guide and `witan scan rules`
# to see what's active.
[scan]
# enabled = {str(scan.enabled).lower()}
# secret_action = "{scan.secret_action}"       # block | redact | warn
# pii_action = "{scan.pii_action}"       # block | redact | warn
# enabled_detectors = []       # empty = every registered detector is active
# disabled_detectors = []      # detector names to turn off; wins over enabled_detectors
# plugins = []                 # dotted "module:Attr" paths to extra scanners
# allowlist = []               # regexes matched against a finding's own span; downgrades to audit-only
# allowlist_hashes = []        # salted sha256(allowlist_salt + span) digests of approved values
# allowlist_salt = ""          # required for allowlist_hashes to take effect
# on_scanner_error = "{scan.on_scanner_error}"       # block | warn

# Per-repo overrides (admin-owned; deliberately no WITAN_SCAN_* env-var form —
# ADR 0001 amendment 2026-07-09). Any ScanConfig field except `overlay` itself.
# [scan.overlay."github.com/example/legacy-repo"]
# secret_action = "warn"        # rolling out scanning on a noisy repo first

# ── [screen] — prompt-injection screening of record text ────────────────────
# Off unless a provider is named. witan ships no provider: install a package
# that registers one under the `witan.classifiers` entry point (or give a
# dotted "module:Attr" path). Records written without one read back marked
# "[NOT security-screened ...]". See docs/write-path-scanning.md.
# Env: WITAN_SCREEN_PROVIDER / WITAN_SCREEN_MODEL
[screen]
# provider = "example-provider"
# model = "example-model"

# ── [claims] — task claim leases ────────────────────────────────────────────
# Seconds a task_claim holds a task before it becomes reclaimable. Read by
# whichever process decides readiness: the deployed server for a remote
# target, this machine for a local store. Env: WITAN_CLAIM_LEASE_SECONDS
[claims]
# lease_seconds = {claims.lease_seconds}

# ── [trackers.<name>] — issue trackers (ADR 0014) ───────────────────────────
# A tracker_url in one of these repos is recorded as synced with that tracker.
# Read by whichever process serves the write.
# [trackers.engineering]
# provider = "github"
# repos = ["myorg/planning"]
"""


class _Target(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    server: str | None = None
    graph: str | None = None
    token: str | None = None
    s3_profile: str | None = None
    s3_region: str | None = None
    author: str | None = None
    agent: str | None = None
    model: str | None = None
    remote_url: str | None = None
    """Overrides WITAN_REMOTE_URL — routes this target's CLI commands through
    a deployed witan MCP endpoint instead of running in-process. See
    RemoteConfig/load_remote_config()."""
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_audience: str | None = None
    match_orgs: list[str] = Field(default_factory=list)
    match_repos: list[str] = Field(default_factory=list)
    match_hosts: list[str] = Field(default_factory=list)
    match_paths: list[str] = Field(default_factory=list)
    """Local checkout path prefixes (e.g. "~/code/work"). See
    witan_core.target_config.match_target for precedence — this is the most
    specific tier, checked before match_repos/match_hosts/match_orgs."""

    @field_validator(
        "match_orgs", "match_repos", "match_hosts", "match_paths", mode="before"
    )
    @classmethod
    def _normalize_match_list(cls, v: object) -> list[str]:
        return to_list(v)


def _load_toml() -> dict:
    """Load WITAN_CONFIG path or ~/.config/witan/config.toml. Returns {} on missing file."""
    return _load_toml_shared(DEFAULT_CONFIG_PATH)


def config_path() -> Path:
    """The config file in effect for this process.

    Reads ``DEFAULT_CONFIG_PATH`` from this module at call time, so tests that
    monkeypatch the constant are observed here the same way ``_load_toml``
    observes them.
    """
    return _resolve_config_path(DEFAULT_CONFIG_PATH)


def _parse_targets(raw: dict) -> list[_Target]:
    return [_Target(name=name, **cfg) for name, cfg in parse_target_tables(raw).items()]


def target_names() -> list[str]:
    """Every ``[targets.<name>]`` in the config file, in file order."""
    return list(parse_target_tables(_load_toml()))


def every_target_config() -> list[tuple[str | None, Config]]:
    """Each target's name and the config it resolves to, after the one a
    directory no target matches resolves to (named ``None``), for a caller that
    must see every store (``setup``).

    The untargeted one selects no target at all: neither ``WITAN_TARGET``,
    which ``witan --target <name>`` exports, nor a ``match_*`` rule.
    """
    return [
        (None, load(untargeted=True)),
        *((name, load(name)) for name in target_names()),
    ]


def _select_target(
    targets: list[_Target], explicit: str | None, project_path: Path | None = None
) -> _Target | None:
    """Pick the target block by name, or by auto-detection when none is named.

    ``project_path`` routes by that checkout alone, as the language server does
    for each workspace folder; without it, by the process's checkout.
    """
    if explicit:
        return named_target(targets, explicit)
    if project_path is not None:
        return match_target_at(targets, project_path)
    return match_target(
        targets, repo_uri=repo_module.detect(), local_path=local_project_path()
    )


def folder_target(folder: Path) -> str | None:
    """The target a witan started in ``folder`` matches, with no override set.

    What a launched agent resolves: its cwd is ``folder`` and the launch
    removes ``WITAN_REPO`` and ``CLAUDE_PROJECT_DIR``, so matching reads that
    folder's own remote and path.

    :param folder: The folder the agent starts in.
    :returns: The matched target's name, or ``None`` for the local store.
    :rtype: str | None
    """
    matched = match_target(
        _parse_targets(_load_toml()),
        repo_uri=repo_module.detect_at(folder),
        local_path=folder,
    )
    return matched.name if matched else None


def load_target(name: str) -> _Target:
    """Return the ``[targets.<name>]`` block itself, by name.

    ``load()`` and ``load_remote_config()`` resolve a target into fully-merged
    settings, applying their own precedence around it: env vars outrank the
    block, and global config.toml keys fill in behind it. Callers that need the
    block's *own* fields read it here instead — ``witan migrate merge
    --from/--to`` resolves a named target's ``server`` and ``remote_url`` to
    the two ends of the merge, and an ambient ``WITAN_MEMORY_URI`` overriding
    the name the user just typed on the command line would defeat the point of
    typing it.
    """
    return named_target(_parse_targets(_load_toml()), name)


class LocalDispatch(BaseModel):
    """Why a CLI invocation is about to use a local store, and how deliberate it is.

    Only meaningful when :func:`load_remote_config` returned ``None`` — that is
    the moment the CLI stops talking to a deployment and opens a file on this
    machine instead. On a laptop that also has deployed targets configured,
    those two outcomes are indistinguishable to the caller: every command
    prints the same success line either way.
    """

    model_config = ConfigDict(frozen=True)

    graph_uri: str
    """The store that will actually take the writes."""

    target_name: str | None
    """The ``[targets.<name>]`` block in effect, or None when none applied."""

    deployed_targets: tuple[str, ...]
    """Names of targets declaring a ``remote_url``. Non-empty means this user
    has a deployment configured, so landing on a local store is a routing
    outcome rather than the only thing that could have happened."""

    deliberate: bool
    """Whether something chose this store, as opposed to it being what is left
    when nothing matched. See :func:`diagnose_local_dispatch`."""


def diagnose_local_dispatch(
    target: str | None = None, *, project_path: Path | None = None
) -> LocalDispatch | None:
    """Classify a local-store dispatch as deliberate or accidental.

    Returns ``None`` when there is nothing to be ambiguous about: no target
    declares a ``remote_url``, so this install has no deployment to have
    reached instead and the local store is simply what witan is.

    Otherwise ``deliberate`` is True when any of these named the store:

    * a target was selected — either explicitly (``--target`` /
      ``WITAN_TARGET``) or by ``match_paths``/``match_repos``/``match_hosts``/
      ``match_orgs`` matching the current checkout. A matched target that
      declares a local ``server`` is a routing rule doing its job.
    * ``WITAN_MEMORY_URI`` is set — the caller named a store outright, which
      outranks every target (see :func:`load`).
    * config.toml sets a global ``server`` — the documented way to say what the
      default store is when no target applies.

    ``deliberate=False`` is the case agent-kit#261's CLI-side twin: run from a
    directory no target matches, the CLI silently opened
    ``~/.local/share/witan/graph.omni`` and reported success, so five task
    closes landed on a laptop while the deployed graph still showed them open.
    Nothing in the output said which graph took the write.
    """
    file_cfg = _load_toml()
    targets = _parse_targets(file_cfg)
    deployed = tuple(t.name for t in targets if t.remote_url)
    if not deployed:
        return None

    selected = _select_target(
        targets, target or os.environ.get("WITAN_TARGET"), project_path
    )
    return LocalDispatch(
        graph_uri=_resolve_path(
            _first(
                os.environ.get("WITAN_MEMORY_URI"),
                selected.server if selected else None,
                file_cfg.get("server"),
                default=str(_DEFAULT_GRAPH_URI),
            )
        ),
        target_name=selected.name if selected else None,
        deployed_targets=deployed,
        deliberate=bool(
            selected or os.environ.get("WITAN_MEMORY_URI") or file_cfg.get("server")
        ),
    )


def _resolve_path(value: str) -> str:
    """Expand ~ in local paths; leave remote URIs untouched."""
    if value.startswith(("http://", "https://", "s3://")):
        return value
    return str(Path(value).expanduser())


def _first(*values: str | None, default: str | None = None) -> str | None:
    for v in values:
        if v:
            return v
    return default


def load(
    target: str | None = None,
    *,
    project_path: Path | None = None,
    untargeted: bool = False,
) -> Config:
    """Load config from file + environment, selecting a named target if applicable.

    Resolution order (highest → lowest precedence):
    1. Environment variables (WITAN_MEMORY_URI, WITAN_AGENT, WITAN_MODEL, …)
    2. Named target: ``target`` arg > WITAN_TARGET env var > auto-detect by
       repo, skipped entirely when ``untargeted``
    3. Global values in config.toml
    4. Hardcoded defaults

    Each target section in config.toml can override ``server``, ``graph``,
    ``token``, ``s3_profile``, ``s3_region``, ``author``, ``agent``, and
    ``model`` — plus, for the CLI's
    remote MCP-client mode, ``remote_url``/``oidc_issuer``/``oidc_client_id``/
    ``oidc_audience`` (see ``RemoteConfig``/``load_remote_config()``, which
    resolves those the same way). Targets are matched against the current
    repo URI detected from ``.git/config`` (or WITAN_REPO), and/or the local
    checkout path (``match_paths`` — see
    ``witan_core.target_config.match_target`` for the full precedence order).
    witan-code reads the same config.toml, so a target can carry its
    ``code_dir`` alongside these fields under one name.

    Example config.toml::

        agent = "claude"
        author = "Alice"

        [targets.work]
        server = "http://witan.internal:8080"
        graph = "council"
        token = "..."
        s3_profile = "work"
        s3_region = "us-east-1"
        author = "Alice <alice@corp.com>"
        agent = "claude"
        model = "claude-opus-4-8"
        match_orgs = ["myorg"]

        [targets.personal]
        server = "~/.local/share/witan-personal/graph.omni"
        match_orgs = ["alice-personal"]
        match_repos = ["github.com/alice/dotfiles"]
        match_paths = ["~/code/personal"]

        [targets.hosted]
        remote_url = "https://witan.example.org/mcp"
        oidc_issuer = "https://sso.example.org/realms/ol-platform-engineering"
        match_orgs = ["ol-platform-engineering"]

    Raises ValueError for an explicitly-requested target that is not defined.
    """
    file_cfg = _load_toml()
    targets = _parse_targets(file_cfg)
    selected = (
        None
        if untargeted
        else _select_target(
            targets, target or os.environ.get("WITAN_TARGET"), project_path
        )
    )

    raw_server = _first(
        os.environ.get("WITAN_MEMORY_URI"),
        selected.server if selected else None,
        file_cfg.get("server"),
        default=str(_DEFAULT_GRAPH_URI),
    )

    return Config(
        graph_uri=_resolve_path(raw_server),
        graph_name=_first(
            os.environ.get("WITAN_MEMORY_GRAPH"),
            selected.graph if selected else None,
            file_cfg.get("graph"),
            default="council",
        ),
        graph_token=_first(
            os.environ.get("WITAN_MEMORY_TOKEN"),
            selected.token if selected else None,
            file_cfg.get("token"),
        ),
        s3_profile=_first(
            os.environ.get("WITAN_S3_PROFILE"),
            selected.s3_profile if selected else None,
            file_cfg.get("s3_profile"),
        ),
        s3_region=_first(
            os.environ.get("WITAN_S3_REGION"),
            selected.s3_region if selected else None,
            file_cfg.get("s3_region"),
        ),
        author=_first(
            os.environ.get("WITAN_AUTHOR"),
            selected.author if selected else None,
            file_cfg.get("author"),
            os.environ.get("USER"),
            default="unknown",
        ),
        queries_dir=_QUERIES_DIR,
        agent=_first(
            os.environ.get("WITAN_AGENT"),
            selected.agent if selected else None,
            file_cfg.get("agent"),
            default="claude",
        ),
        model=_first(
            os.environ.get("WITAN_MODEL"),
            selected.model if selected else None,
            file_cfg.get("model"),
        ),
        target_name=selected.name if selected else None,
    )
