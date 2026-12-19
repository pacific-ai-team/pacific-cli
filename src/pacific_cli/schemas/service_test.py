"""Entity schemas: a file creates a type, the same file edited updates it, and every edit is in its history.

The fake server keeps attributes the way ``PATCH /public/v1/entity-schemas/{id}``
does: an attribute is kept only when sent with its id, one without an id is new,
and a new one whose label files to an existing attribute's key is refused. An
edit is saved as a draft beside the definition in use, which only
``?draft=true`` reads back.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import JsonValue, SecretStr

from pacific_cli.auth.client import PacificCliApiClient
from pacific_cli.auth.config import PacificCliEnvironment, PacificCliSettings
from pacific_cli.auth.oauth import PacificCliOAuthService
from pacific_cli.auth.profiles import PacificCliProfileService
from pacific_cli.auth.types import (
    PacificCliApiError,
    PacificCliApiKeyCredential,
    PacificCliError,
    PacificCliProfileSource,
    PacificCliResolvedProfile,
)
from pacific_cli.schemas.service import PacificCliEntitySchemaService

BASE = "http://pacific.test"
PATH = "/public/v1/entity-schemas"

COMPANY_YAML = """\
entity_type: Company
description: A company we lend to or invest in
attributes:
  - display_name: Net Leverage
    description: Net debt divided by EBITDA, as a multiple
    value_type: number
  - display_name: Sector
    description: The industry the company operates in
    value_type: text
"""


#: Where the fake's approval_required refusal sends a person to approve.
APPROVAL_URL = "http://pacific.test/approvals/0193f6a2-0000-7000-8000-00000000a991"


class FakeEntitySchemasApi:
    """The entity-schema routes. Each bearer is one caller: whether an organization
    rule asks for an approval before it writes."""

    callers: dict[str, bool] = {
        "sk_writer": False,
        "sk_needs_approval": True,
    }

    def __init__(self, *, page_size: int = 50) -> None:
        self.page_size = page_size
        #: The definition in use, per schema; what the list and a plain read answer.
        self.schemas: dict[UUID, dict[str, JsonValue]] = {}
        #: The newest unrun edit, per schema; only ``?draft=true`` answers it.
        self.drafts: dict[UUID, dict[str, JsonValue]] = {}
        self.history: dict[UUID, list[dict[str, JsonValue]]] = {}
        #: attribute id -> the monitors watching it.
        self.watched: dict[UUID, list[UUID]] = {}
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[JsonValue] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        needs_approval = self.callers[
            request.headers["Authorization"].removeprefix("Bearer ")
        ]
        if needs_approval and request.method != "GET":
            return httpx.Response(
                403,
                json={
                    "detail": {
                        "reason": "approval_required",
                        "message": "createEntitySchema needs an approval: approve "
                        f"it at {APPROVAL_URL}, then run it again.",
                        "tool": "createEntitySchema",
                        "approval_url": APPROVAL_URL,
                    }
                },
            )
        body = json.loads(request.content) if request.content else None
        self.bodies.append(body)
        rest = request.url.path.removeprefix(PATH).strip("/")
        parts = rest.split("/") if rest else []
        match request.method, parts:
            case "GET", []:
                return self._page(request)
            case "POST", []:
                return self._create(body)
            case "GET", [schema_id]:
                return self._read(
                    UUID(schema_id), draft=request.url.params.get("draft") == "true"
                )
            case "PATCH", [schema_id]:
                return self._edit(UUID(schema_id), body)
            case "GET", [schema_id, "history"]:
                edits = self.history.get(UUID(schema_id))
                if edits is None:
                    return httpx.Response(404, json={"detail": "Not Found"})
                return httpx.Response(
                    200,
                    json={"data": edits[::-1], "has_more": False, "next_cursor": "end"},
                )
        return httpx.Response(404, json={"detail": "Not Found"})

    def _page(self, request: httpx.Request) -> httpx.Response:
        rows = list(self.schemas.values())
        start = int(request.url.params.get("cursor", "0"))
        page = rows[start : start + self.page_size]
        more = start + self.page_size < len(rows)
        return httpx.Response(
            200,
            json={
                "data": page,
                "has_more": more,
                "next_cursor": str(start + self.page_size),
            },
        )

    def _create(self, body: JsonValue) -> httpx.Response:
        assert isinstance(body, dict)
        if any(
            str(row["entity_type"]).casefold() == str(body["entity_type"]).casefold()
            for row in self.schemas.values()
        ):
            return httpx.Response(409, json={"detail": "Schema already exists"})
        schema_id = uuid4()
        attributes = body.get("attributes") or []
        assert isinstance(attributes, list)
        self.schemas[schema_id] = {
            "id": str(schema_id),
            "entity_type": body["entity_type"],
            "description": body["description"],
            "attributes": [self._stored(attribute) for attribute in attributes],
            "created_at": "2026-12-05T00:00:00Z",
            "created_by_name": "Matt",
            "updated_by_name": None,
            "origin": "api",
            "visibility": "org",
            "draft": False,
            "revision": "r1",
        }
        self.history[schema_id] = [
            {
                "edited_at": "2026-12-05T00:00:00Z",
                "edited_by_name": "Matt",
                "is_create": True,
            }
        ]
        return httpx.Response(
            200, json={"id": str(schema_id), "created_at": "2026-12-05T00:00:00Z"}
        )

    def _read(self, schema_id: UUID, *, draft: bool) -> httpx.Response:
        if schema_id not in self.schemas:
            return httpx.Response(
                404, json={"detail": {"reason": "entity_schema_not_found"}}
            )
        return httpx.Response(
            200, json=self.newest(schema_id) if draft else self.schemas[schema_id]
        )

    def newest(self, schema_id: UUID) -> dict[str, JsonValue]:
        """The definition an edit lands on: the waiting draft, else the one in use."""
        return self.drafts.get(schema_id, self.schemas[schema_id])

    def _edit(self, schema_id: UUID, body: JsonValue) -> httpx.Response:
        assert isinstance(body, dict)
        schema = dict(self.newest(schema_id))
        current = schema["attributes"]
        assert isinstance(current, list)
        by_id = {UUID(str(a["id"])): a for a in current if isinstance(a, dict)}
        keys = {
            str(a["display_name"]).casefold(): UUID(str(a["id"]))
            for a in by_id.values()
        }
        sent = body.get("attributes")
        assert isinstance(sent, list)
        kept: list[JsonValue] = []
        for attribute in sent:
            assert isinstance(attribute, dict)
            if "id" not in attribute:
                clash = keys.get(str(attribute["display_name"]).casefold())
                if clash is not None:
                    return self._identity(409, clash)
                kept.append(self._stored(attribute))
                continue
            attribute_id = UUID(str(attribute["id"]))
            if attribute_id not in by_id:
                return self._identity(409, attribute_id, reason="unknown_attribute_id")
            kept.append({**by_id[attribute_id], **attribute})
        kept_ids = {UUID(str(a["id"])) for a in kept if isinstance(a, dict)}
        for attribute_id, monitors in self.watched.items():
            if attribute_id in by_id and attribute_id not in kept_ids:
                return httpx.Response(
                    409,
                    json={
                        "detail": {
                            "reason": "attribute_in_use",
                            "attribute_id": str(attribute_id),
                            "monitor_ids": [str(m) for m in monitors],
                            "message": "A monitor condition watches this attribute.",
                        }
                    },
                )
        schema["attributes"] = kept
        schema["description"] = body.get("description", schema["description"])
        schema["draft"] = True
        self.drafts[schema_id] = schema
        self.history[schema_id].append(
            {
                "edited_at": "2026-12-05T01:00:00Z",
                "edited_by_name": "Matt",
                "is_create": False,
                "change": {
                    "attributes_added": [
                        str(a["display_name"])
                        for a in kept
                        if isinstance(a, dict) and UUID(str(a["id"])) not in by_id
                    ],
                    "attributes_removed": [
                        str(a["display_name"])
                        for i, a in by_id.items()
                        if i not in kept_ids
                    ],
                    "attributes_changed": [],
                },
            }
        )
        return httpx.Response(200, json=schema)

    @staticmethod
    def _stored(attribute: JsonValue) -> dict[str, JsonValue]:
        assert isinstance(attribute, dict)
        return {
            "id": str(uuid4()),
            "display_name": attribute["display_name"],
            "description": attribute["description"],
            "value_type": attribute.get("value_type") or "text",
            "cardinality": "one",
        }

    @staticmethod
    def _identity(
        status: int, attribute_id: UUID, *, reason: str = "attribute_id_missing"
    ) -> httpx.Response:
        detail = {
            "reason": reason,
            "attribute_id": str(attribute_id),
            "message": "Send the attribute's id to keep it.",
            "refusals": [],
        }
        return httpx.Response(status, json={"detail": detail})


@pytest.fixture
def api() -> FakeEntitySchemasApi:
    return FakeEntitySchemasApi()


def _client(handle: object, tmp_path: Path, *, bearer: str) -> PacificCliApiClient:
    settings = PacificCliSettings(config_dir=tmp_path)
    http = httpx.Client(transport=httpx.MockTransport(handle))  # type: ignore[arg-type] -- a bound handler
    return PacificCliApiClient(
        PacificCliResolvedProfile(
            name=None,
            source=PacificCliProfileSource.ENVIRONMENT_ONLY,
            base_url=BASE,
            credential=PacificCliApiKeyCredential(api_key=SecretStr(bearer)),
            credential_from_environment=True,
        ),
        http=http,
        profiles=PacificCliProfileService(
            settings,
            environment=PacificCliEnvironment(
                profile=None, api_key=None, base_url=None
            ),
        ),
        oauth=PacificCliOAuthService(http, settings=settings),
        settings=settings,
    )


def _service(
    api: FakeEntitySchemasApi, tmp_path: Path, *, bearer: str = "sk_writer"
) -> PacificCliEntitySchemaService:
    return PacificCliEntitySchemaService(_client(api.handle, tmp_path, bearer=bearer))


def _file(tmp_path: Path, text: str, *, name: str = "company.yaml") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_apply_creates_then_edits_by_label_keeping_ids(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    schemas = _service(api, tmp_path)
    created = schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))
    before = {
        a["display_name"]: a["id"] for a in api.schemas[created.schema_id]["attributes"]
    }  # type: ignore[union-attr,index]

    edited_yaml = COMPANY_YAML.replace(
        "  - display_name: Sector\n    description: The industry the company operates in\n    value_type: text\n",
        "  - display_name: net leverage\n    description: Net debt over EBITDA\n    value_type: number\n"
        "  - display_name: Interest Coverage\n    description: EBITDA over interest expense\n    value_type: number\n",
    ).replace(
        "  - display_name: Net Leverage\n    description: Net debt divided by EBITDA, as a multiple\n    value_type: number\n",
        "",
    )
    edited = schemas.apply(schemas.read_document(_file(tmp_path, edited_yaml)))

    assert created.created and created.added == ["Net Leverage", "Sector"]
    assert not edited.created and edited.schema_id == created.schema_id
    assert edited.added == ["Interest Coverage"]
    assert edited.removed == ["Sector"]
    assert edited.draft
    after = {
        a["display_name"]: a["id"] for a in api.newest(created.schema_id)["attributes"]
    }  # type: ignore[union-attr,index]
    # Matched by label in any case, so its extracted values keep their attribute.
    assert after["net leverage"] == before["Net Leverage"]
    assert len(api.schemas) == 1
    # The definition in use is untouched until a FindAll runs the draft.
    assert (
        api.schemas[created.schema_id]["description"]
        == "A company we lend to or invest in"
    )


def test_history_lists_the_create_and_each_edit_newest_first(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    schemas = _service(api, tmp_path)
    created = schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))
    schemas.apply(
        schemas.read_document(
            _file(
                tmp_path,
                COMPANY_YAML + "  - display_name: EBITDA\n    description: Earnings\n",
            )
        )
    )

    edits = [reply.parsed for reply in schemas.history(schemas.schema_id("company"))]

    assert [edit.is_create for edit in edits] == [False, True]
    assert edits[0].change is not None
    assert edits[0].change.attributes_added == ["EBITDA"]
    assert schemas.schema_id(str(created.schema_id)) == created.schema_id


def test_list_walks_every_page_and_keeps_each_body_as_served(tmp_path: Path) -> None:
    api = FakeEntitySchemasApi(page_size=1)
    schemas = _service(api, tmp_path)
    for name in ("Company", "Fund", "Deal"):
        schemas.apply(
            schemas.read_document(
                _file(tmp_path, f"entity_type: {name}\ndescription: d\n")
            )
        )

    listed = list(schemas.schemas())

    assert [reply.parsed.entity_type for reply in listed] == ["Company", "Fund", "Deal"]
    assert listed[0].raw["visibility"] == "org"  # type: ignore[index,call-overload]


def test_removing_a_watched_attribute_names_the_monitor(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    schemas = _service(api, tmp_path)
    created = schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))
    attributes = api.schemas[created.schema_id]["attributes"]
    assert isinstance(attributes, list) and isinstance(attributes[0], dict)
    monitor_id = uuid4()
    api.watched[UUID(str(attributes[0]["id"]))] = [monitor_id]

    with pytest.raises(PacificCliApiError) as refused:
        schemas.apply(
            schemas.read_document(
                _file(
                    tmp_path, "entity_type: Company\ndescription: d\nattributes: []\n"
                )
            )
        )

    assert refused.value.message.startswith("409 attribute_in_use: A monitor condition")
    assert str(monitor_id) in refused.value.message
    assert "pacific monitors delete" in refused.value.message


def test_a_write_that_needs_an_approval_says_where_to_give_it(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    schemas = _service(api, tmp_path, bearer="sk_needs_approval")

    with pytest.raises(PacificCliApiError) as refused:
        schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))

    assert refused.value.message == (
        "403 approval_required: createEntitySchema needs an approval: approve it "
        f"at {APPROVAL_URL}, then run it again."
    )
    assert api.schemas == {}


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        ("entity_type: Company\n", "description"),
        (
            "entity_type: Company\ndescription: d\nattributes:\n  - display_name: X\n    description: y\n    valuetype: number\n",
            "valuetype",
        ),
        ("entity_type: [unclosed\n", "not an entity schema"),
    ],
)
def test_a_bad_file_is_refused_before_anything_is_sent(
    api: FakeEntitySchemasApi, tmp_path: Path, text: str, complaint: str
) -> None:
    with pytest.raises(PacificCliError) as refused:
        PacificCliEntitySchemaService.read_document(_file(tmp_path, text))

    assert complaint in refused.value.message
    assert api.calls == []


def test_a_json_file_is_read_too(api: FakeEntitySchemasApi, tmp_path: Path) -> None:
    path = _file(
        tmp_path,
        json.dumps({"entity_type": "Fund", "description": "A fund"}),
        name="fund.json",
    )

    document = PacificCliEntitySchemaService.read_document(path)

    assert document.entity_type == "Fund" and document.attributes == []


def test_an_unknown_name_is_an_error_naming_the_list_command(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    with pytest.raises(PacificCliError) as refused:
        _service(api, tmp_path).schema_id("Nope")

    assert "pacific schemas list" in refused.value.message


def test_apply_takes_ids_from_the_waiting_draft_not_the_definition_in_use(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    """A second edit before any FindAll run must keep the draft's attributes.

    Here the draft re-created Sector under a new id; matching against the
    definition in use would send that stale id, which the server refuses.
    """
    schemas = _service(api, tmp_path)
    created = schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))
    in_use = api.schemas[created.schema_id]
    draft_sector = uuid4()
    api.drafts[created.schema_id] = {
        **in_use,
        "draft": True,
        "attributes": [
            *[a for a in in_use["attributes"] if a["display_name"] != "Sector"],  # type: ignore[union-attr,index]
            {
                "id": str(draft_sector),
                "display_name": "Sector",
                "description": "d",
                "value_type": "text",
            },
        ],
    }

    edited = schemas.apply(schemas.read_document(_file(tmp_path, COMPANY_YAML)))

    sent = api.bodies[-1]
    assert isinstance(sent, dict) and isinstance(sent["attributes"], list)
    ids = {a["display_name"]: a["id"] for a in sent["attributes"]}  # type: ignore[index]
    assert ids["Sector"] == str(draft_sector)
    assert edited.added == [] and edited.removed == []


def test_a_file_that_is_not_utf8_is_a_one_line_error(
    api: FakeEntitySchemasApi, tmp_path: Path
) -> None:
    path = tmp_path / "company.yaml"
    path.write_bytes(b"entity_type: Caf\xe9\n")

    with pytest.raises(PacificCliError) as refused:
        PacificCliEntitySchemaService.read_document(path)

    assert refused.value.message.startswith(f"Could not read {path}")
    assert api.calls == []


def test_an_empty_page_that_leaves_data_out_is_an_empty_page(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"has_more": False, "next_cursor": "end"})

    schemas = PacificCliEntitySchemaService(
        _client(handle, tmp_path, bearer="sk_writer")
    )

    assert list(schemas.schemas()) == []
