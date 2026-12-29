"""Check package layout and imports without running the application."""

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.util import resolve_name
from pathlib import Path
from tokenize import open as open_python

LAYERS = {"models", "repositories", "services"}
ROOTS = ("delivery", "simulator", "analytics", "airflow/dags")
ENTRIES = {"delivery.api", "delivery.kafka_worker", "simulator.main"}
ZONES = {
    "delivery.clients": 1,
    "delivery.couriers": 1,
    "delivery.zones": 1,
    "delivery.matching": 1,
    "delivery.orders": 1,
    "delivery.shifts": 1,
    "delivery.api": 1,
    "delivery.outbox": 2,
    "delivery.event_log": 2,
    "delivery.kafka_worker": 2,
    "simulator": 3,
    "analytics": 3,
    "airflow.dags": 3,
}

# Add the dotted path in the same PR that introduces each entity package.
REQUIRED: set[str] = {
    "delivery.clients",
    "delivery.couriers",
    "delivery.zones",
    "delivery.matching",
    "delivery.orders",
    "delivery.shifts",
    "delivery.outbox",
    "delivery.event_log",
}


def zone(name: str) -> int | None:
    for prefix, owner in ZONES.items():
        if name == prefix or name.startswith(prefix + "."):
            return owner
    return None


def check_entries(root: Path) -> list[str]:
    errors = []
    for name in ("delivery", "simulator"):
        if not (root / name / "__init__.py").is_file():
            errors.append(f"{name}: missing application package")
    for entry in sorted(ENTRIES):
        path = root.joinpath(*entry.split("."))
        if not path.with_suffix(".py").is_file():
            errors.append(f"{entry}: missing entry point")
    return errors


def entity_packages(root: Path) -> Iterator[Path]:
    for base in ("delivery", "simulator", "analytics"):
        for path in sorted((root / base).glob("*")):
            if path.is_dir() and not path.name.startswith(("_", ".")):
                yield path


def check_structure(root: Path, required: set[str]) -> list[str]:
    errors = check_entries(root)
    found = set()
    for path in entity_packages(root):
        name = ".".join(path.relative_to(root).parts)
        found.add(name)
        if zone(name) is None:
            errors.append(f"{name}: missing zone in ZONES")
        for folder in [path, *(path / item for item in sorted(LAYERS))]:
            init = folder / "__init__.py"
            if not init.is_file():
                errors.append(f"{init.relative_to(root)}: missing")
    for name in sorted(found - required):
        errors.append(f"{name}: register package in REQUIRED")
    for name in sorted(required - found):
        errors.append(f"{name}: required package missing")
    if not found and not required:
        print("No migrated entities yet. Checking existing modules only.")
        for old in (
            "delivery/matching.py",
            "delivery/outbox.py",
            "simulator/api_client.py",
        ):
            if not (root / old).is_file():
                errors.append(f"{old}: missing legacy module, check REQUIRED")
    print(f"Entity packages: {len(found)}, registered: {len(required)}")
    return errors


@dataclass(frozen=True)
class Edge:
    path: Path
    line: int
    source: str
    target: str


def imports(tree: ast.Module, package: str) -> Iterator[tuple[int, str, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                first = item.name.split(".")[0]
                yield node.lineno, item.asname or first, item.name
        if isinstance(node, ast.ImportFrom):
            prefix = "." * node.level + (node.module or "")
            base = resolve_name(prefix, package)
            for item in node.names:
                yield (
                    node.lineno,
                    item.asname or item.name,
                    f"{base}.{item.name}",
                )


def read_module(root: Path, path: Path, exports: dict[str, str]) -> list[Edge]:
    rel = path.relative_to(root)
    module = ".".join(rel.with_suffix("").parts).removesuffix(".__init__")
    package = (
        module if path.name == "__init__.py" else module.rpartition(".")[0]
    )
    with open_python(path) as stream:
        tree = ast.parse(stream.read(), filename=str(rel))
    top = {node.lineno for node in tree.body}
    edges = []
    for line, alias, target in imports(tree, package):
        edges.append(Edge(rel, line, module, target))
        if line in top:
            exports[f"{module}.{alias}"] = target
    return edges


def origins(target: str, exports: dict[str, str]) -> Iterator[str]:
    # Follow a named export, not every dependency of an imported service.
    seen = set()
    while target not in seen:
        yield target
        seen.add(target)
        if target not in exports:
            break
        target = exports[target]


def violation(source: str, target: str) -> str | None:
    src = set(source.split(".")) & LAYERS
    dst = set(target.split(".")) & LAYERS
    if target.endswith(".*") and target.startswith(
        ("delivery.", "simulator.", "analytics.", "airflow.dags.")
    ):
        return "internal wildcard import"
    if "models" in src and dst & {"repositories", "services"}:
        return "models cannot import repositories or services"
    if "repositories" in src and "services" in dst:
        return "repositories cannot import services"
    if "services" in src and target.split(".")[0] == "fastapi":
        return "services cannot import FastAPI"
    if "repositories" in dst:
        if source in ENTRIES or source.startswith("airflow.dags."):
            return "entry point must call a service"
        if zone(source) != zone(target):
            return "cross-zone repository access"
    return None


def check(root: Path, required: set[str]) -> list[str]:
    errors = check_structure(root, required)
    edges = []
    exports = {}
    paths = [p for base in ROOTS for p in (root / base).rglob("*.py")]
    print(f"Python files checked: {len(paths)}")
    if not paths:
        errors.append("no application files found")
    for path in sorted(paths):
        try:
            edges.extend(read_module(root, path, exports))
        except (SyntaxError, ImportError, ValueError) as exc:
            errors.append(f"{path.relative_to(root)}: {exc}")
    for edge in edges:
        for target in origins(edge.target, exports):
            reason = violation(edge.source, target)
            if reason:
                errors.append(
                    f"{edge.path}:{edge.line}: {edge.source} -> "
                    f"{target}: {reason}"
                )
                break
    return errors


if __name__ == "__main__":
    problems = check(Path(__file__).resolve().parents[1], REQUIRED)
    for problem in problems:
        print(problem, file=sys.stderr)
    raise SystemExit(bool(problems))
