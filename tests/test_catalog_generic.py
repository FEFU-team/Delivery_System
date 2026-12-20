"""Unit tests for GenericCatalogRepository and CatalogService."""

import pytest
from psycopg2.errors import ForeignKeyViolation

from delivery._catalog import (
    CatalogEntryInUse,
    CatalogEntryNotFound,
    CatalogService,
    GenericCatalogRepository,
)
from delivery.clients import (
    Client,
    ClientInput,
    delete_client,
    get_client,
    rename_client,
)
from delivery.clients.repositories import ClientRepository
from delivery.clients.services import catalog as clients_catalog
from delivery.couriers import (
    Courier,
    CourierInput,
    delete_courier,
    get_courier,
    rename_courier,
)
from delivery.couriers.repositories import CourierRepository
from delivery.couriers.services import catalog as couriers_catalog
from delivery.zones import (
    Zone,
    ZoneInput,
    delete_zone,
    get_zone,
    rename_zone,
)
from delivery.zones.repositories import ZoneRepository
from delivery.zones.services import catalog as zones_catalog


class _FakeCursor:
    def __init__(self, *, one=None, many=None, error=None) -> None:
        self.one = one
        self.many = many if many is not None else []
        self.error = error
        self.executed: list[tuple[object, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement, params=()) -> None:
        self.executed.append((statement, params))
        if self.error is not None:
            raise self.error

    def fetchone(self):
        return self.one

    def fetchall(self):
        return list(self.many)


class _FakeConnection:
    def __init__(self, cursor: _FakeCursor) -> None:
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.committed = True
        else:
            self.rolled_back = True
        return False

    def cursor(self) -> _FakeCursor:
        return self._cursor

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("bad_table", ["orders", "shifts", "users", ""])
def test_generic_repository_rejects_unlisted_table(bad_table):
    with pytest.raises(ValueError, match="Unsupported catalog table"):
        GenericCatalogRepository(table=bad_table, model=Courier)


@pytest.mark.parametrize(
    ("repo_cls", "model_cls", "expected_table"),
    [
        (ClientRepository, Client, "clients"),
        (CourierRepository, Courier, "couriers"),
        (ZoneRepository, Zone, "zones"),
    ],
)
def test_repository_maps_rows_to_entity_model(
    repo_cls, model_cls, expected_table
):
    repo = repo_cls()
    assert repo.table == expected_table
    assert repo.model is model_cls

    cursor = _FakeCursor(one=(7, "Alice"), many=[(1, "A"), (2, "B")])
    assert repo.insert(cursor, "Alice") == model_cls(id=7, name="Alice")
    assert repo.get(cursor, 7) == model_cls(id=7, name="Alice")
    assert repo.update(cursor, 7, "Alice") == model_cls(id=7, name="Alice")
    assert repo.delete(cursor, 7) == model_cls(id=7, name="Alice")
    assert repo.list_all(cursor) == [
        model_cls(id=1, name="A"),
        model_cls(id=2, name="B"),
    ]


def test_catalog_service_commits_on_rename_and_returns_typed_model():
    cursor = _FakeCursor(one=(5, "Updated Courier"))
    conn = _FakeConnection(cursor)
    service = CatalogService[CourierInput, Courier](
        repository=CourierRepository(),
        entity_name="Courier",
        db_connect=lambda: conn,
    )

    result = service.rename(5, CourierInput(name="Updated Courier"))

    assert result == Courier(id=5, name="Updated Courier")
    assert conn.committed is True
    assert conn.rolled_back is False
    assert conn.closed is True


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("get", (99,)),
        ("rename", (99, ClientInput(name="New"))),
        ("delete", (99,)),
    ],
)
def test_catalog_service_raises_not_found_and_rolls_back(action, args):
    cursor = _FakeCursor(one=None)
    conn = _FakeConnection(cursor)
    service = CatalogService[ClientInput, Client](
        repository=ClientRepository(),
        entity_name="Client",
        db_connect=lambda: conn,
    )

    with pytest.raises(CatalogEntryNotFound, match="Client 99 not found"):
        getattr(service, action)(*args)

    assert conn.committed is False
    assert conn.rolled_back is True
    assert conn.closed is True


def test_catalog_service_translates_fk_violation_and_rolls_back():
    cursor = _FakeCursor(error=ForeignKeyViolation("in use"))
    conn = _FakeConnection(cursor)
    service = CatalogService[ZoneInput, Zone](
        repository=ZoneRepository(),
        entity_name="Zone",
        db_connect=lambda: conn,
    )

    with pytest.raises(CatalogEntryInUse, match="Zone 1 is in use"):
        service.delete(1)

    assert conn.committed is False
    assert conn.rolled_back is True
    assert conn.closed is True


@pytest.mark.parametrize(
    (
        "service_obj",
        "id_kwarg",
        "input_cls",
        "model_cls",
        "get_fn",
        "rename_fn",
        "delete_fn",
    ),
    [
        (
            clients_catalog.client_service,
            "client_id",
            ClientInput,
            Client,
            get_client,
            rename_client,
            delete_client,
        ),
        (
            couriers_catalog.courier_service,
            "courier_id",
            CourierInput,
            Courier,
            get_courier,
            rename_courier,
            delete_courier,
        ),
        (
            zones_catalog.zone_service,
            "zone_id",
            ZoneInput,
            Zone,
            get_zone,
            rename_zone,
            delete_zone,
        ),
    ],
)
def test_public_catalog_functions_accept_keyword_id_arguments(
    monkeypatch,
    service_obj,
    id_kwarg,
    input_cls,
    model_cls,
    get_fn,
    rename_fn,
    delete_fn,
):
    cursor = _FakeCursor(one=(42, "Renamed"))
    conn = _FakeConnection(cursor)
    monkeypatch.setattr(service_obj, "_connect", lambda: conn)

    assert get_fn(**{id_kwarg: 42}) == model_cls(id=42, name="Renamed")
    assert rename_fn(
        **{id_kwarg: 42, "data": input_cls(name="Renamed")}
    ) == model_cls(id=42, name="Renamed")
    assert delete_fn(**{id_kwarg: 42}) is None
    assert conn.committed is True
    assert conn.rolled_back is False
