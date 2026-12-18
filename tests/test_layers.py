"""Regression cases for the repository's static import checks."""

import pytest

from tools.check_layers import check

PACKAGES = {"delivery.orders", "delivery.outbox", "simulator.orders"}


def write(root, filename, content=""):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def project(tmp_path):
    for filename in (
        "delivery/__init__.py",
        "delivery/api.py",
        "delivery/kafka_worker.py",
        "simulator/__init__.py",
        "simulator/main.py",
    ):
        write(tmp_path, filename)
    for package in PACKAGES:
        directory = package.replace(".", "/")
        write(tmp_path, f"{directory}/__init__.py")
        for layer in ("models", "repositories", "services"):
            write(tmp_path, f"{directory}/{layer}/__init__.py")
    return tmp_path


def test_service_can_use_own_repository_and_public_service(project):
    write(project, "delivery/api.py", "from delivery.orders import create")
    write(
        project, "delivery/orders/__init__.py", "from .services import create"
    )
    write(
        project,
        "delivery/orders/services/__init__.py",
        "from ..repositories import save\n"
        "from delivery.outbox.services import publish\n"
        "def create(): save(); publish()\n",
    )
    write(
        project,
        "delivery/orders/repositories/__init__.py",
        "from ..models import Order",
    )
    assert check(project, PACKAGES) == []


@pytest.mark.parametrize(
    ("filename", "statement", "reason"),
    [
        ("delivery/orders/models/a.py", "from ..services import f", "models"),
        (
            "delivery/orders/models/a.py",
            "from ..repositories import save",
            "models",
        ),
        (
            "delivery/orders/repositories/a.py",
            "from ..services import f",
            "repositories cannot",
        ),
        (
            "delivery/orders/services/a.py",
            "import fastapi as web",
            "FastAPI",
        ),
        (
            "delivery/api.py",
            "from .orders.repositories import save",
            "entry point",
        ),
        (
            "delivery/orders/services/a.py",
            "from ...outbox.repositories import save",
            "cross-zone",
        ),
        (
            "simulator/main.py",
            "import simulator.orders.repositories",
            "entry point",
        ),
        ("delivery/api.py", "from delivery.orders import *", "wildcard"),
    ],
)
def test_invalid_import(project, filename, statement, reason):
    write(project, filename, statement)
    (error,) = check(project, PACKAGES)
    assert f"{filename}:1:" in error.replace("\\", "/")
    assert reason in error


def test_repository_reexport_cannot_bypass_service(project):
    write(
        project,
        "delivery/orders/__init__.py",
        "from .repositories import save as store",
    )
    write(project, "delivery/api.py", "from .orders import store as create")
    assert any("entry point" in e for e in check(project, PACKAGES))


def test_empty_project_is_an_error(tmp_path):
    assert "no application files found" in check(tmp_path, set())


def test_missing_package_and_unregistered_packages(project):
    errors = check(project, {"delivery.shifts"})
    assert "delivery.shifts: required package missing" in errors
    assert "delivery.orders: register package in REQUIRED" in errors


def test_missing_layer(project):
    (project / "delivery/orders/models/__init__.py").unlink()
    errors = check(project, PACKAGES)
    assert any("models" in e and "missing" in e for e in errors)
