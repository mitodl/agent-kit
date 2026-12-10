"""Cross-repo interface-binding extractors for the Layer-2.5 bridge.

A *binding* is a point where a repo PROVIDES or CONSUMES a shared contract that
crosses repo boundaries: an environment variable, a shared package, a service /
deploy unit, or an HTTP endpoint. Bindings from every indexed repo accumulate in
one shared bridge store; cross-repo linkages are found by grouping on
``(kind, key_norm)``.

Extraction is HEURISTIC and syntactic — regex over source text for a handful of
well-formed, high-signal patterns, matching the same best-effort ethos as the
symbol indexer. It will miss dynamic construction and occasionally over-match.

Two tiers:
  * Tier A (``extract_file_bindings``) — per source file; rides the per-file walk
    the indexer already does. Env-var + package *consumers*, endpoint consumers.
  * Tier B (``extract_repo_bindings``) — once per repo over well-known files that
    are not otherwise indexed: OpenAPI specs (endpoint providers), Pulumi stack
    configs (env-var providers), service definitions, package.json and
    pyproject.toml (package providers).

Each consumer ``ParsedBinding`` carries a ``confidence`` score (0.0–1.0) computed
by stacking independent heuristics at extraction time.  Higher scores indicate
more likely genuine cross-repo calls; callers can filter on ``min_confidence`` to
suppress phantom edges without hardcoding library names.
"""

import functools
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import repo as repo_module

# ── Binding record ────────────────────────────────────────────────


@dataclass
class ParsedBinding:
    kind: str  # env_var | package | service | endpoint
    key: str  # raw as written (METHOD path, pkg name, env NAME)
    key_norm: str  # normalized join key
    role: str  # provider | consumer | shared
    file: str  # repo-relative source path
    # service anchor variant (repo | image | name), or "operation" for an
    # endpoint keyed on a generated client operation (`operation_key`)
    sub_kind: str | None = None
    symbol_id: str | None = None  # filled by the indexer (Tier A) via line lookup
    line: int | None = None
    language: str | None = None
    framework: str | None = None
    generic: bool = False
    # Confidence that this binding represents a genuine cross-repo call (0.0–1.0).
    # 1.0 for provider bindings (always genuine); computed for consumer endpoint
    # bindings by _compute_file_confidence.  Defaults to 1.0 so non-endpoint
    # consumers and providers pass through unfiltered.
    confidence: float = 1.0
    # Canonical symbol string (docs/SYMBOL_FORMAT.md), filled at bridge-write
    # time by canonical_symbol() once the repo's package identity is known.
    symbol: str | None = None


# Generic env names that appear in unrelated repos — extracted but flagged so
# cross-repo impact can de-prioritize them (a `DEBUG` edit doesn't "touch" 40 repos).
GENERIC_ENV = frozenset(
    {
        "DEBUG",
        "PORT",
        "HOST",
        "HOSTNAME",
        "PATH",
        "HOME",
        "USER",
        "ENV",
        "ENVIRONMENT",
        "LOG_LEVEL",
        "LOGLEVEL",
        "TZ",
        "LANG",
        "SECRET_KEY",
        "NODE_ENV",
        "PYTHONPATH",
        "TMPDIR",
        "PWD",
        "SHELL",
    }
)


# ── Key normalization ─────────────────────────────────────────────


def normalize_endpoint(path: str) -> str:
    """Collapse path params so producer and consumer URLs join.

    ``/api/v1/articles/{id}/`` · `` `/api/v1/articles/${x}/` `` · ``:id`` all
    normalize to ``/api/v1/articles/{}``. Strips one trailing slash.
    """
    path = path.strip().strip("`\"'")
    # Drop a leading scheme://host so consumer absolute URLs match relative paths.
    path = re.sub(r"^[a-z]+://[^/]+", "", path)
    path = re.sub(r"\$\{[^}]*\}|\{[^}]*\}|:[^/]+", "{}", path)
    path = re.sub(r"/+", "/", path)
    return path.rstrip("/") or "/"


def normalize_operation(operation: str) -> str:
    """Fold an OpenAPI ``operationId`` and its generated client method together.

    openapi-generator camel-cases the spec's ``operationId`` into the method
    name, so ``v3_program_enrollments_list`` and ``v3ProgramEnrollmentsList``
    (and ``user_enrollments_list_v3`` / ``userEnrollmentsListV3``) are one
    operation. Lowercasing and dropping every non-alphanumeric character gives
    both ``v3programenrollmentslist``.
    """
    return re.sub(r"[^a-z0-9]", "", operation.lower())


_OPERATION_PREFIX = "op:"


def operation_key(package: str, operation: str) -> str:
    """The ``key_norm`` of one operation of a generated client package.

    ``op:<client package>:<normalized operation>``. The package is part of the
    key because operationIds repeat across providers: ``users_me_retrieve`` is
    in both mit-learn's and mitxonline's specs, and only the client package a
    call goes through says which one it reaches.
    """
    return f"{_OPERATION_PREFIX}{package}:{normalize_operation(operation)}"


def normalize_key(kind: str, key: str) -> str:
    if kind == "endpoint" and key.strip().startswith(_OPERATION_PREFIX):
        # Already a join key; the `:param` rule below would collapse it.
        return key.strip()
    if kind == "endpoint":
        # key may be "METHOD /path"; normalize only the path part.
        _method, _, rest = key.partition(" ")
        if rest:
            return normalize_endpoint(rest)
        return normalize_endpoint(key)
    return key.strip()


# ── Canonical symbol strings (docs/SYMBOL_FORMAT.md) ──────────────
#
# {scheme}:{manager}:{package}:{version}:{descriptor} — five colon-separated
# fields; descriptor is terminal (parse with maxsplit=4). "." = empty/unknown.
# Providers are qualified with the repo's PackageIdentity; consumers emit
# unresolved external symbols (".") except package imports, which name their
# package at the reference site.

_SYMBOL_SCHEME = {
    "endpoint": "http",
    "env_var": "env",
    "package": "pkg",
    "service": "svc",
}

_MANAGER_BY_FRAMEWORK = {"npm": "npm", "python": "pypi"}


def _esc(field: str) -> str:
    return field.replace("%", "%25").replace(":", "%3A")


def canonical_symbol(binding: ParsedBinding, identity=None) -> str:
    """Build the canonical symbol string for ``binding``.

    ``identity`` is the repo's ``package_map.PackageIdentity``; only provider
    bindings use it (consumers stay unresolved by design).
    """
    scheme = _SYMBOL_SCHEME.get(binding.kind, binding.kind)
    provider = binding.role == "provider"

    if binding.kind == "package":
        manager = _MANAGER_BY_FRAMEWORK.get(binding.framework or "", ".")
        package = binding.key_norm
        version = identity.version if provider and identity else "."
        descriptor = "."
    else:
        manager = identity.manager if provider and identity else "."
        package = identity.name if provider and identity else "."
        version = identity.version if provider and identity else "."
        if binding.kind == "endpoint":
            method, _, rest = binding.key.strip().partition(" ")
            method = method.upper() if rest else "*"
            descriptor = f"{method} {binding.key_norm}"
        elif binding.kind == "service":
            descriptor = f"{binding.sub_kind or '.'}/{binding.key_norm}"
        else:
            descriptor = binding.key_norm

    prefix = ":".join(_esc(f) for f in (scheme, manager, package, version))
    return f"{prefix}:{descriptor}"


@dataclass(frozen=True)
class ParsedSymbol:
    scheme: str
    manager: str
    package: str
    version: str
    descriptor: str


def _unesc(field: str) -> str:
    # Inverse of _esc: %3A first, %25 last (so an escaped "%253A" round-trips
    # to the literal "%3A" instead of ":").
    return field.replace("%3A", ":").replace("%25", "%")


def parse_symbol(symbol: str) -> ParsedSymbol | None:
    """Split a canonical symbol string into its five fields.

    The descriptor is terminal and may contain colons, so split with
    ``maxsplit=4``; only the first four fields are percent-decoded
    (descriptors are never encoded). Returns None on a malformed string.
    """
    parts = symbol.split(":", 4)
    if len(parts) != 5:
        return None
    scheme, manager, package, version = (_unesc(p) for p in parts[:4])
    return ParsedSymbol(scheme, manager, package, version, parts[4])


def _binding(kind, key, role, file, *, sub_kind=None, **kw) -> ParsedBinding:
    key_norm = normalize_key(kind, key)
    generic = kind == "env_var" and key in GENERIC_ENV
    return ParsedBinding(
        kind=kind,
        key=key,
        key_norm=key_norm,
        role=role,
        file=file,
        sub_kind=sub_kind,
        generic=generic,
        **kw,
    )


# ── Tier A: per-file consumers (regex over source text) ───────────

_PY_ENV = (
    # get_string("NAME", ...) and friends from the settings-helper convention.
    re.compile(
        r"\bget_(?:string|bool|int|float|list_of_str)\s*\(\s*[\"']([A-Z][A-Z0-9_]*[A-Z0-9])[\"']"
    ),
    # os.getenv("NAME") / os.environ.get("NAME")
    re.compile(
        r"\bos\.(?:getenv|environ\.get)\s*\(\s*[\"']([A-Z][A-Z0-9_]*[A-Z0-9])[\"']"
    ),
    # os.environ["NAME"]
    re.compile(r"\bos\.environ\s*\[\s*[\"']([A-Z][A-Z0-9_]*[A-Z0-9])[\"']"),
)

_TS_ENV = (
    # process.env.NAME / process.env["NAME"]
    re.compile(
        r"\bprocess\.env(?:\.([A-Z][A-Z0-9_]*[A-Z0-9])|\[\s*[\"']([A-Z][A-Z0-9_]*[A-Z0-9])[\"'])"
    ),
    # env("NAME") runtime accessor
    re.compile(r"\benv\s*\(\s*[\"']([A-Z][A-Z0-9_]*[A-Z0-9])[\"']"),
)

# Shared internal packages. ol-django publishes each package as a PEP 420
# namespace child of `mitol`, so the importable name is the join key on both
# sides (see `_python_package_providers`).
_PY_NAMESPACE = "mitol"
_PY_PKG_NAME = rf"{_PY_NAMESPACE}\.[a-z0-9_]+"
_PY_PKG = re.compile(
    rf"\b(?:from|import)\s+({_PY_PKG_NAME})|include\(\s*[\"']({_PY_PKG_NAME})"
)
_PY_PKG_DOTTED = re.compile(rf"({_PY_PKG_NAME})(?:\.|$)")


def shared_namespace(top: str) -> bool:
    """Whether the top-level Python package ``top`` is the root of the shared
    packages, so a name under it can be one :func:`consumed_package` takes."""
    return top == _PY_NAMESPACE


def consumed_package(dotted: str) -> str | None:
    """The shared package a dotted Python name falls under, or ``None``.

    The same package names the consumer bindings above are extracted for, so a
    name under ``mitol.common`` gives ``mitol.common`` and a name outside the
    shared namespaces gives ``None``. The indexer records cross-repo symbol
    uses (``bridge.ExternalUse``) only for names this accepts.
    """
    match = _PY_PKG_DOTTED.match(dotted)
    return match.group(1) if match else None


_TS_PKG = re.compile(r"(?:from|require\()\s*[\"'](@mitodl/[A-Za-z0-9._-]+)")

# Generated OpenAPI clients: a named value import (not `import type`) of API
# classes from an `@mitodl/` package, optionally through its `/vN` subpath, and
# an instance made from one of them with `new`. `client_instances` joins the two.
_TS_CLIENT_IMPORT = re.compile(
    r"""\bimport\s+(?!type\b)\{([^}]*)\}\s*from\s*[\"'](@mitodl/[A-Za-z0-9._-]+)(?:/v\d+)?[\"']"""
)
_TS_CLIENT_NEW = re.compile(
    # A type annotation may wrap onto the next line (`const api:\n  XApi = new
    # XApi(`), but stops where the next line starts another statement, so an
    # uninitialized `let x: T` in semicolon-free code can't claim the client
    # declared after it.
    r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
    r"(?::(?:[^=;\n]|\n(?!\s*(?:const|let|var|export|import|function|class|type|interface)\b))+)?"
    r"=\s*new\s+([A-Za-z_$][\w$]*)\s*\("
)

# Endpoint consumer path literals (string/template literals that look like API
# paths). Conservative: the value must start with "/" and contain an "api/"
# segment, to keep noise down. Matches both "/api/v1/x" and "/foo/api/x".
_TS_ENDPOINT = re.compile(r"""[\"'`](/[\w./${}:()@-]*?api/[\w./${}:()@-]*)[\"'`]""")

_PY_FRAMEWORK = "django"


# ── Confidence scoring ────────────────────────────────────────────
#
# Score starts at 0.5 (neutral).  Independent heuristics add or subtract deltas.
# Final score is clamped to [0.0, 1.0].  Only endpoint consumer bindings are
# scored; other kinds default to confidence=1.0.
#
# File-level heuristics (evaluated at extraction time, no bridge-store access):
#   load_test_path      -0.6  path segment is load_testing, benchmark, perf, k6, locust
#   load_test_framework -0.6  imports k6, locust, artillery, gatling (structural pattern)
#   same_origin_helper  -0.3  relative import (./...) to csrf/fetch/api-client file
#   client_directory    +0.2  path segment is clients, integrations, services, api-client
#
# There is deliberately no penalty for a relative URL or a generated file.
# `_TS_ENDPOINT` only matches paths starting with "/", so every consumer it
# extracts is relative: a relative_url penalty (-0.5 from the 0.5 baseline)
# put every endpoint consumer under `build_graph`'s 0.5 cutoff and no endpoint
# edge could form. Behind the API gateway a relative path is the normal way one
# frontend calls another service. A generated OpenAPI client is the most exact
# consumer evidence there is; when it is a client for the repo's OWN API, the
# repo's spec provides the same paths and self_provided_key suppresses it.
#
# Store-level heuristics (applied later in bridge.py by adjust_confidence).
# The cross-repo half of each comes from OTHER repos' Stage 1 symbol table
# (RepoSymbol `exported` rows, docs/SYMBOL_TABLE.md) — the deduplicated
# artifact those repos' own writes already produced, not a re-derivation
# from raw bindings:
#   self_provided_key   -0.5  consumer repo also provides same key_norm
#   known_provider_pkg  +0.3  imported package matches a provider package slug from
#                             a different repo's Stage 1 symbol table

_LOAD_TEST_PATH_SEGMENTS = frozenset(
    ["load_testing", "benchmark", "perf", "k6", "locust"]
)

# Load-test framework import patterns (name-agnostic structural detection).
# Matches: import ... from 'k6', import ... from 'k6/http', require('locust'),
# import { ... } from 'artillery', etc.
_LOAD_TEST_FRAMEWORK = re.compile(
    r"""(?:from|require\()\s*[\"'](?:k6(?:/[^\"']*)?|locust|artillery|gatling)[\"']"""
)

# Same-origin helper: relative import (starts with ./ or ../) to a file whose
# basename suggests a CSRF/fetch/api-client wrapper.
_SAME_ORIGIN_RELATIVE = re.compile(
    r"""(?:from|require\()\s*[\"'](\.\.?/[^\"']*?(?:csrf|fetch|api[-_]?client|http[-_]?client)[^\"']*)[\"']""",
    re.IGNORECASE,
)

_CLIENT_PATH_SEGMENTS = re.compile(
    r"(?:^|/)(?:clients|integrations|services|api[-_]client)(?:/|$)"
)


def _compute_file_confidence(file: str, content: str) -> float:
    """Score an endpoint consumer binding using file-level heuristics only.

    Returns a value in [0.0, 1.0].  Store-dependent adjustments
    (self_provided_key, known_provider_package) are applied later by
    ``adjust_confidence`` in bridge.py after the bridge store is queried.
    """
    score = 0.5

    # Penalties
    parts = set(file.replace("\\", "/").split("/"))
    if parts & _LOAD_TEST_PATH_SEGMENTS:
        score -= 0.6

    if _LOAD_TEST_FRAMEWORK.search(content):
        score -= 0.6

    if _SAME_ORIGIN_RELATIVE.search(content):
        score -= 0.3

    # Boosts
    file_lower = "/" + file.lower().replace("\\", "/")
    if _CLIENT_PATH_SEGMENTS.search(file_lower):
        score += 0.2

    return max(0.0, min(1.0, score))


def adjust_confidence(
    binding: "ParsedBinding",
    *,
    consumer_repo: str,
    provider_keys: "frozenset[tuple[str, str]]",
    has_known_provider_package: bool = False,
) -> "ParsedBinding":
    """Apply store-dependent confidence adjustments in-place and return the binding.

    Only adjusts endpoint consumer bindings; all others are returned untouched.

    ``provider_keys``            — set of ``(repo, key_norm)`` pairs for ALL
                                   provider records, including rows where
                                   repo==consumer_repo (so the self_provided_key
                                   penalty fires when the consumer repo also
                                   provides the same key_norm).
    ``has_known_provider_package``— True when the consumer file is known to import
                                   a package tracked as a provider in a different
                                   repo in the bridge store (derived from
                                   co-located package consumer bindings in the
                                   same file).
    """
    if binding.kind != "endpoint" or binding.role != "consumer":
        return binding

    score = binding.confidence

    if (consumer_repo, binding.key_norm) in provider_keys:
        score -= 0.5

    if has_known_provider_package:
        score += 0.3

    binding.confidence = max(0.0, min(1.0, score))
    return binding


def extract_file_bindings(text: str, language: str, file: str) -> list[ParsedBinding]:
    """Tier A — consumer bindings from one source file's text.

    ``symbol_id`` is left None here; the indexer fills it by line containment.

    Endpoint consumer bindings receive a ``confidence`` score computed from
    file-level heuristics (``_compute_file_confidence``).  Store-dependent
    adjustments (self_provided_key, known_provider_package) are applied later
    by ``adjust_confidence`` in bridge.py.

    All bindings are emitted regardless of their confidence score; the
    ``min_confidence`` filter in ``cross_repo_edges`` / ``build_graph`` decides
    which ones become graph edges.
    """
    out: list[ParsedBinding] = []
    if language == "python":
        for pat in _PY_ENV:
            for m in pat.finditer(text):
                name = m.group(1)
                out.append(
                    _binding(
                        "env_var",
                        name,
                        "consumer",
                        file,
                        line=_line_of(text, m.start()),
                        language=language,
                        framework=_PY_FRAMEWORK,
                    )
                )
        for m in _PY_PKG.finditer(text):
            pkg = m.group(1) or m.group(2)
            out.append(
                _binding(
                    "package",
                    pkg,
                    "consumer",
                    file,
                    line=_line_of(text, m.start()),
                    language=language,
                    framework="python",
                )
            )
    elif language in ("typescript", "javascript"):
        for pat in _TS_ENV:
            for m in pat.finditer(text):
                name = next(g for g in m.groups() if g)
                out.append(
                    _binding(
                        "env_var",
                        name,
                        "consumer",
                        file,
                        line=_line_of(text, m.start()),
                        language=language,
                        framework="nextjs",
                    )
                )
        for m in _TS_PKG.finditer(text):
            out.append(
                _binding(
                    "package",
                    m.group(1),
                    "consumer",
                    file,
                    line=_line_of(text, m.start()),
                    language=language,
                    framework="npm",
                )
            )
        for m in _TS_ENDPOINT.finditer(text):
            raw = m.group(1)
            conf = _compute_file_confidence(file, text)
            b = _binding(
                "endpoint",
                raw,
                "consumer",
                file,
                line=_line_of(text, m.start()),
                language=language,
                framework="nextjs",
            )
            b.confidence = conf
            out.append(b)
    return out


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def client_instances(text: str) -> dict[str, str]:
    """Instance name -> client package for the generated clients a file makes.

    ``const programEnrollmentsApi = new ProgramEnrollmentsApi(...)`` after
    ``import { ProgramEnrollmentsApi } from "@mitodl/mitxonline-api-axios/v3"``
    gives ``{"programEnrollmentsApi": "@mitodl/mitxonline-api-axios"}``. An
    ``as`` alias is the class's local name. A type-only import, whole or per
    name, gives nothing an instance can be built from.
    """
    classes = _imported_client_classes(text)
    if not classes:
        return {}
    return {
        m.group(1): classes[m.group(2)]
        for m in _TS_CLIENT_NEW.finditer(text)
        if m.group(2) in classes
    }


def _imported_client_classes(text: str) -> dict[str, str]:
    """Local class name -> client package, for each value import from an
    ``@mitodl/`` client package."""
    classes: dict[str, str] = {}
    for m in _TS_CLIENT_IMPORT.finditer(text):
        for spec in m.group(1).split(","):
            parts = spec.split()
            if not parts or parts[0] == "type":
                continue
            local = parts[2] if len(parts) == 3 and parts[1] == "as" else parts[0]
            classes[local] = m.group(2)
    return classes


def operation_consumer(
    package: str,
    call: str,
    operation: str,
    file: str,
    *,
    line: int,
    language: str,
    confidence: float,
) -> ParsedBinding:
    """A call of a generated client method, as an endpoint consumer.

    ``call`` is the call as written
    (``programEnrollmentsApi.v3ProgramEnrollmentsList``) and ``operation`` the
    method name, which joins the provider's ``operationId`` through
    :func:`operation_key`.
    """
    return ParsedBinding(
        kind="endpoint",
        key=call,
        key_norm=operation_key(package, operation),
        role="consumer",
        file=file,
        sub_kind="operation",
        line=line,
        language=language,
        framework="openapi-client",
        confidence=confidence,
    )


# ── Tier B: repo-level providers (well-known files) ───────────────

_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".next",
}


def extract_repo_bindings(
    base: Path, repo: str, client_packages: tuple[str, ...] = ()
) -> tuple[list[ParsedBinding], set[str]]:
    """Tier B — provider bindings from a repo's well-known files.

    Each sub-extractor is best-effort; a malformed file yields nothing rather
    than aborting. ``repo`` is the canonical HTTPS slug (used to self-join
    service deploy targets).

    Also returns every config file scanned, whether or not it produced a
    binding, for the caller to purge. None of them is a Tier A source file, so
    the indexer never reports one as touched, and a file that stops producing
    bindings (a `pyproject.toml` whose `mitol/<pkg>/` was deleted, an OpenAPI
    spec with its paths removed) would otherwise keep its old rows forever.
    ``__main__.py`` is left out: Tier A parses it too, so purging it on a run
    that skipped it as unchanged would drop its consumer bindings.

    ``client_packages`` are the generated client packages built from this
    repo's OpenAPI specs (``package_map.client_packages``). Each spec
    operation is also provided once per package, keyed on its ``operationId``.
    """
    out: list[ParsedBinding] = []
    sources: set[str] = set()
    for path in _walk(base):
        rel = _rel(path, base)
        name = path.name
        try:
            if name == "__main__.py":
                out.extend(_service_anchors(path, rel))
                continue
            if name.startswith("Pulumi.") and path.suffix in (".yaml", ".yml"):
                extract = _pulumi_env_vars
            elif name == "package.json":
                extract = _package_provider
            elif name == "pyproject.toml":
                extract = _python_package_providers
            elif _looks_like_openapi(path):
                extract = functools.partial(
                    _openapi_endpoints, client_packages=client_packages
                )
            else:
                continue
            sources.add(rel)
            out.extend(extract(path, rel))
        except Exception:  # noqa: BLE001, S112 — one bad file must not abort the repo
            continue
    return out, sources


def _walk(base: Path):
    # git's listing where there is one, for the indexer's reason (see
    # `indexer._collect_files`): a package.json or OpenAPI spec inside an
    # ignored virtualenv or build tree is not one of this repo's providers.
    listed = repo_module.unignored_files(base)
    for path in base.rglob("*") if listed is None else listed:
        if not path.is_file() or any(part in _SKIP_DIRS for part in path.parts):
            continue
        yield path


def _rel(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.name


def _looks_like_openapi(path: Path) -> bool:
    if path.suffix not in (".json", ".yaml", ".yml"):
        return False
    if path.name.lower() in (
        "openapi.json",
        "openapi.yaml",
        "openapi.yml",
        "schema.yaml",
    ):
        return True
    return "openapi" in path.parts


def _pulumi_env_vars(path: Path, rel: str) -> list[ParsedBinding]:
    """Env-var providers: keys of any `<project>:env_vars` map in a stack config."""
    import yaml

    data = yaml.safe_load(path.read_text()) or {}
    config = data.get("config", data) if isinstance(data, dict) else {}
    out: list[ParsedBinding] = []
    for cfg_key, value in (config or {}).items():
        if cfg_key.endswith(":env_vars") and isinstance(value, dict):
            for env_name in value:
                if isinstance(env_name, str):
                    out.append(
                        _binding(
                            "env_var", env_name, "provider", rel, framework="pulumi"
                        )
                    )
    return out


_SVC_REPO = re.compile(
    r"github\.get_repository\(\s*full_name\s*=\s*[\"']([^\"']+)[\"']"
)
_SVC_IMAGE = re.compile(r"application_image_repository\s*=\s*[\"']([^\"']+)[\"']")
_SVC_NAME = re.compile(r"application_name\s*=\s*[\"']([^\"']+)[\"']")


def _service_anchors(path: Path, rel: str) -> list[ParsedBinding]:
    """Service/deploy anchors from an ol-infrastructure application __main__.py.

    The repo full_name is normalized to its canonical HTTPS URI so it joins
    against the deployed repo's own slug (kind=service, key_norm=<that URI>).
    sub_kind ("repo" | "image" | "name") distinguishes anchor types without
    packing the variant into the key string — joining on (kind, key_norm) works
    even when the consumer records only the bare URI/name.
    """
    text = path.read_text()
    out: list[ParsedBinding] = []
    for m in _SVC_REPO.finditer(text):
        raw = m.group(1)
        uri = f"https://github.com/{raw}" if "/" in raw and "://" not in raw else raw
        out.append(
            _binding(
                "service",
                uri,
                "provider",
                rel,
                sub_kind="repo",
                line=_line_of(text, m.start()),
                framework="pulumi",
            )
        )
    for m in _SVC_IMAGE.finditer(text):
        out.append(
            _binding(
                "service",
                m.group(1),
                "provider",
                rel,
                sub_kind="image",
                line=_line_of(text, m.start()),
                framework="pulumi",
            )
        )
    for m in _SVC_NAME.finditer(text):
        out.append(
            _binding(
                "service",
                m.group(1),
                "provider",
                rel,
                sub_kind="name",
                line=_line_of(text, m.start()),
                framework="pulumi",
            )
        )
    return out


def _package_provider(path: Path, rel: str) -> list[ParsedBinding]:
    """A repo that publishes an @mitodl/* package provides it."""
    data = json.loads(path.read_text())
    name = data.get("name")
    if isinstance(name, str) and name.startswith("@mitodl/"):
        return [_binding("package", name, "provider", rel, framework="npm")]
    return []


def _python_package_providers(path: Path, rel: str) -> list[ParsedBinding]:
    """A Python distribution that ships a ``mitol.<pkg>`` package provides it.

    Keyed on the importable name, not the distribution name
    (``mitol-django-common``), because the import is all a consumer's source
    shows. Only children of the shared namespace count: every app repo has a
    pyproject.toml next to its own top-level Django apps, and those are not
    published for anyone else to import.
    """
    namespace = path.parent / _PY_NAMESPACE
    if not namespace.is_dir() or (namespace / "__init__.py").exists():
        return []
    return [
        _binding(
            "package",
            f"{_PY_NAMESPACE}.{init.parent.name}",
            "provider",
            rel,
            language="python",
            framework="python",
        )
        for init in sorted(namespace.glob("*/__init__.py"))
    ]


_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


def _openapi_endpoints(
    path: Path, rel: str, client_packages: tuple[str, ...] = ()
) -> list[ParsedBinding]:
    """Endpoint providers: every path+method in a drf-spectacular OpenAPI spec.

    An operation with an ``operationId`` is also provided once per package in
    ``client_packages``, as an ``operation`` row whose ``key`` is the
    normalized path and whose ``key_norm`` is :func:`operation_key`. A
    generated client's call joins that row, since the call holds no path.
    """
    import yaml

    raw = path.read_text()
    data = json.loads(raw) if path.suffix == ".json" else yaml.safe_load(raw)
    if not isinstance(data, dict) or "paths" not in data:
        return []
    out: list[ParsedBinding] = []
    for url, methods in (data.get("paths") or {}).items():
        if not isinstance(methods, dict):
            continue
        for method, operation in methods.items():
            if method.lower() not in _HTTP_METHODS:
                continue
            key = f"{method.upper()} {url}"
            out.append(_binding("endpoint", key, "provider", rel, framework="drf"))
            out.extend(_operation_providers_for(url, operation, rel, client_packages))
    return out


def _operation_providers_for(
    url: str, operation: object, rel: str, client_packages: tuple[str, ...]
) -> list[ParsedBinding]:
    """One ``operation`` provider row per client package for a spec operation
    with an ``operationId``; none without one."""
    operation_id = operation.get("operationId") if isinstance(operation, dict) else None
    if not isinstance(operation_id, str) or not operation_id:
        return []
    return [
        ParsedBinding(
            kind="endpoint",
            key=normalize_endpoint(url),
            key_norm=operation_key(package, operation_id),
            role="provider",
            file=rel,
            sub_kind="operation",
            framework="drf",
        )
        for package in client_packages
    ]
