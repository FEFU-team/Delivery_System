"""Unit tests for GenericCatalogRepository and CatalogService."""

from datetime import UTC, datetime

import pytest
from psycopg2.errors import ForeignKeyViolation, UniqueViolation

from delivery._catalog import (
    CatalogEntryInUse,
    CatalogEntryNotFound,
    CatalogService,
    GenericCatalogRepository,
)
from delivery._errors import ConflictError
from delivery.clients import (
    Client,
    ClientInput,
    ClientUpdate,
    delete_client,
    get_client,
    rename_client,
    update_client,
)
from delivery.clients.repositories import ClientRepository
from delivery.clients.services import catalog as clients_catalog
from delivery.couriers import (
    Courier,
    CourierInput,
    CourierUpdate,
    delete_courier,
    get_courier,
    rename_courier,
    update_courier,
)
from delivery.couriers.repositories import CourierRepository
from delivery.couriers.services import catalog as couriers_catalog
from delivery.zones import (
    Zone,
    ZoneInput,
    ZoneUpdate,
    delete_zone,
    get_zone,
    rename_zone,
    update_zone,
)
from delivery.zones.repositories import ZoneRepository
from delivery.zones.services import catalog as zones_catalog

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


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


class _FakeUniqueError(UniqueViolation):
    def __init__(self, constraint_name: str) -> None:
        super().__init__("duplicate key")
        self._constraint_name = constraint_name

    @property
    def diag(self):
        class _Diag:
            def __init__(self, name: str) -> None:
                self.constraint_name = name

        return _Diag(self._constraint_name)


@pytest.mark.parametrize("bad_table", ["orders", "shifts", "users", ""])
def test_generic_repository_rejects_unlisted_table(bad_table):
    with pytest.raises(ValueError, match="Unsupported catalog table"):
        GenericCatalogRepository(
            table=bad_table,
            model=Courier,
            columns=("id", "name"),
            insert_fields=("name",),
            update_fields=frozenset({"name"}),
        )


def test_generic_repository_rejects_unknown_columns_and_fields():
    with pytest.raises(ValueError, match="must include id"):
        GenericCatalogRepository(
            table="clients",
            model=Client,
            columns=("name",),
            insert_fields=("name",),
            update_fields=frozenset({"name"}),
        )
    with pytest.raises(ValueError, match="Unknown search_fields"):
        GenericCatalogRepository(
            table="clients",
            model=Client,
            columns=("id", "name"),
            insert_fields=("name",),
            update_fields=frozenset({"name"}),
            search_fields=("missing",),
        )
    repo = ClientRepository()
    cursor = _FakeCursor()
    with pytest.raises(ValueError, match="Unsupported insert fields"):
        repo.insert(cursor, {"name": "Alice", "bad_col": 1})
    with pytest.raises(ValueError, match="Unsupported update fields"):
        repo.update_fields(cursor, 1, {"bad_col": 1})


@pytest.mark.parametrize(
    ("repo_cls", "model_cls", "expected_table", "row", "expected"),
    [
        (
            ClientRepository,
            Client,
            "clients",
            (7, "Alice", "+7999", "a@ex.com", NOW),
            Client(
                id=7,
                name="Alice",
                phone="+7999",
                email="a@ex.com",
                created_at=NOW,
            ),
        ),
        (
            CourierRepository,
            Courier,
            "couriers",
            (7, "Bob", "+7888", "bike", True, NOW),
            Courier(
                id=7,
                name="Bob",
                phone="+7888",
                transport_type="bike",
                is_active=True,
                created_at=NOW,
            ),
        ),
        (
            ZoneRepository,
            Zone,
            "zones",
            (7, "Center", "CENTER", "Downtown", True, NOW),
            Zone(
                id=7,
                name="Center",
                code="CENTER",
                description="Downtown",
                is_active=True,
                created_at=NOW,
            ),
        ),
    ],
)
def test_repository_maps_full_rows_to_entity_model(
    repo_cls, model_cls, expected_table, row, expected
):
    repo = repo_cls()
    assert repo.table == expected_table
    assert repo.model is model_cls

    cursor = _FakeCursor(one=row, many=[row])
    insert_values = {
        field: getattr(expected, field) for field in repo.insert_fields
    }
    assert repo.insert(cursor, insert_values) == expected
    assert repo.get(cursor, 7) == expected
    assert repo.update(cursor, 7, expected.name) == expected
    assert repo.update_fields(cursor, 7, {"name": expected.name}) == expected
    assert repo.delete(cursor, 7) == expected
    assert repo.list_all(cursor) == [expected]

    page_cursor = _FakeCursor(one=(1,), many=[row])
    items, total = repo.list_page(page_cursor, q="a", limit=10, offset=0)
    assert items == [expected]
    assert total == 1
    # Count + select queries both receive ILIKE pattern for each search field.
    assert len(page_cursor.executed) == 2
    assert len(page_cursor.executed[0][1]) == len(repo.search_fields)


def test_repository_rejects_truncated_row():
    repo = ClientRepository()
    cursor = _FakeCursor(one=(7, "Alice"))
    with pytest.raises(ValueError):
        repo.get(cursor, 7)


def test_catalog_service_commits_on_rename_and_returns_typed_model():
    row = (5, "Updated Courier", "+7999", "car", True, NOW)
    cursor = _FakeCursor(one=row)
    conn = _FakeConnection(cursor)
    service = CatalogService[
        CourierInput, CourierUpdate, Courier, CourierRepository
    ](
        repository=CourierRepository(),
        entity_name="Courier",
        id_field="courier_id",
        db_connect=lambda: conn,
    )

    result = service.rename(5, CourierInput(name="Updated Courier"))

    assert result == Courier(
        id=5,
        name="Updated Courier",
        phone="+7999",
        transport_type="car",
        is_active=True,
        created_at=NOW,
    )
    assert conn.committed is True
    assert conn.rolled_back is False
    assert conn.closed is True


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("get", (99,)),
        ("rename", (99, ClientInput(name="New"))),
        ("update", (99, ClientUpdate(phone="+7000"))),
        ("delete", (99,)),
    ],
)
def test_catalog_service_raises_not_found_and_rolls_back(action, args):
    cursor = _FakeCursor(one=None)
    conn = _FakeConnection(cursor)
    service = CatalogService[
        ClientInput, ClientUpdate, Client, ClientRepository
    ](
        repository=ClientRepository(),
        entity_name="Client",
        id_field="client_id",
        db_connect=lambda: conn,
    )

    with pytest.raises(CatalogEntryNotFound, match="Client 99 not found"):
        getattr(service, action)(*args)

    assert conn.committed is False
    assert conn.rolled_back is True
    assert conn.closed is True


def test_catalog_service_translates_fk_and_unique_violations():
    fk_conn = _FakeConnection(_FakeCursor(error=ForeignKeyViolation("in use")))
    zone_service = CatalogService[ZoneInput, ZoneUpdate, Zone, ZoneRepository](
        repository=ZoneRepository(),
        entity_name="Zone",
        id_field="zone_id",
        unique_constraints={"zones_code_unique": ("code", "duplicate code")},
        db_connect=lambda: fk_conn,
    )
    with pytest.raises(CatalogEntryInUse, match="Zone 1 is in use"):
        zone_service.delete(1)
    assert fk_conn.rolled_back is True
    assert fk_conn.closed is True

    dup_conn = _FakeConnection(
        _FakeCursor(error=_FakeUniqueError("zones_code_unique"))
    )
    dup_service = CatalogService[ZoneInput, ZoneUpdate, Zone, ZoneRepository](
        repository=ZoneRepository(),
        entity_name="Zone",
        id_field="zone_id",
        unique_constraints={"zones_code_unique": ("code", "duplicate code")},
        db_connect=lambda: dup_conn,
    )
    with pytest.raises(ConflictError) as exc:
        dup_service.create(ZoneInput(name="Zone", code="CENTER"))
    assert exc.value.code == "DUPLICATE_VALUE"
    assert exc.value.details == {"field": "code"}
    assert dup_conn.rolled_back is True


@pytest.mark.parametrize(
    (
        "service_obj",
        "id_kwarg",
        "input_cls",
        "update_cls",
        "row",
        "expected",
        "get_fn",
        "update_fn",
        "rename_fn",
        "delete_fn",
    ),
    [
        (
            clients_catalog.client_service,
            "client_id",
            ClientInput,
            ClientUpdate,
            (42, "Renamed", None, None, NOW),
            Client(id=42, name="Renamed", created_at=NOW),
            get_client,
            update_client,
            rename_client,
            delete_client,
        ),
        (
            couriers_catalog.courier_service,
            "courier_id",
            CourierInput,
            CourierUpdate,
            (42, "Renamed", None, "foot", True, NOW),
            Courier(id=42, name="Renamed", created_at=NOW),
            get_courier,
            update_courier,
            rename_courier,
            delete_courier,
        ),
        (
            zones_catalog.zone_service,
            "zone_id",
            ZoneInput,
            ZoneUpdate,
            (42, "Renamed", None, None, True, NOW),
            Zone(id=42, name="Renamed", created_at=NOW),
            get_zone,
            update_zone,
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
    update_cls,
    row,
    expected,
    get_fn,
    update_fn,
    rename_fn,
    delete_fn,
):
    cursor = _FakeCursor(one=row)
    conn = _FakeConnection(cursor)
    monkeypatch.setattr(service_obj, "_connect", lambda: conn)

    assert get_fn(**{id_kwarg: 42}) == expected
    assert (
        update_fn(**{id_kwarg: 42, "data": update_cls(name="Renamed")})
        == expected
    )
    assert (
        rename_fn(**{id_kwarg: 42, "data": input_cls(name="Renamed")})
        == expected
    )
    assert delete_fn(**{id_kwarg: 42}) is None
    assert conn.committed is True
    assert conn.rolled_back is False
