"""Every app shows the agent its tool schemas the same way."""

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APPS = sorted(
    p
    for p in (REPO / "src" / "coworker_bench" / "environment" / "apps").iterdir()
    if p.is_dir() and not p.name.startswith("_")
)
SHARED_SCHEMA = REPO / "src" / "coworker_bench" / "environment" / "apps" / "_shared" / "mcp_schema"


def _own_files(app: Path):
    for path in app.rglob("*"):
        if ".venv" not in path.relative_to(app).parts:
            yield path


def test_apps_are_found():
    assert len(APPS) >= 6, [a.name for a in APPS]


def test_no_app_carries_its_own_mcp_schema():
    own = [str(p.relative_to(REPO)) for app in APPS for p in _own_files(app) if p.is_dir() and p.name == "mcp_schema"]
    assert own == []


def test_every_app_installs_the_shared_mcp_schema():
    for app in APPS:
        pyproject = tomllib.loads((app / "pyproject.toml").read_text())
        source = pyproject["tool"]["uv"]["sources"]["mcp-schema"]["path"]
        assert (app / source).resolve() == SHARED_SCHEMA, f"{app.name}: mcp-schema from {source}"


def _locked(app: Path, name: str) -> dict:
    lock = tomllib.loads((app / "uv.lock").read_text())
    [package] = [p for p in lock["package"] if p["name"] == name]
    return package


def test_every_app_locks_the_same_fastmcp():
    """Every app must lock the same fastmcp version, not a mix of a git commit (2.14.4.dev2), 3.2.4, 3.3.1 and
    3.4.3.
    """
    versions = {app.name: _locked(app, "fastmcp")["version"] for app in APPS}
    assert len(set(versions.values())) == 1, versions
    for app in APPS:
        assert "registry" in _locked(app, "fastmcp")["source"], f"{app.name}: fastmcp not from the package index"


def test_every_app_locks_mcp_schema_from_the_shared_folder():
    for app in APPS:
        source = _locked(app, "mcp-schema")["source"]
        assert (app / source["directory"]).resolve() == SHARED_SCHEMA, f"{app.name}: {source}"


def _flatten(model) -> dict:
    import sys

    sys.path.insert(0, str(SHARED_SCHEMA))
    try:
        from mcp_schema import flatten_schema
    finally:
        sys.path.remove(str(SHARED_SCHEMA))
    return flatten_schema(model.model_json_schema())


def test_nullable_marks_exactly_the_fields_that_accept_null():
    """`nullable` must mark exactly the fields that accept null. A non-required field must not get it, so
    `page: int = 1` does not invite a null that validation refuses. A required `str | None` must get it.
    """
    from pydantic import BaseModel

    class Request(BaseModel):
        page: int = 1
        cursor: str | None = None
        note: str | None

    props = _flatten(Request)["properties"]
    assert "nullable" not in props["page"]
    assert props["cursor"]["nullable"] is True
    assert props["note"]["nullable"] is True
    assert props["page"]["description"] == "(Optional)"
    assert props["note"].get("description") is None


def test_inlined_model_keeps_the_fields_own_description_and_property_names_are_data():
    """Inlining a $ref must keep the field's own description, and a property named "default" must stay, not be
    dropped as if it were the keyword.
    """
    from pydantic import BaseModel, Field

    class Inner(BaseModel):
        """Inner model."""

        x: int

    class Outer(BaseModel):
        inner: Inner = Field(description="What the inner part is for.")
        default: str

    flat = _flatten(Outer)
    assert flat["properties"]["inner"]["description"] == "What the inner part is for."
    assert flat["properties"]["inner"]["properties"] == {"x": {"type": "integer"}}
    assert "default" in flat["properties"] and "$defs" not in flat


def test_discriminated_union_keeps_its_variants_without_a_dangling_mapping():
    from typing import Annotated, Literal

    from pydantic import BaseModel, Field

    class A(BaseModel):
        type: Literal["a"]
        size: int = 0

    class B(BaseModel):
        type: Literal["b"]

    class Request(BaseModel):
        op: Annotated[A | B, Field(discriminator="type")]

    op = _flatten(Request)["properties"]["op"]
    assert "discriminator" not in op and "$ref" not in str(op)
    assert [v["properties"]["type"]["const"] for v in op["oneOf"]] == ["a", "b"]
    assert op["oneOf"][0]["properties"]["size"]["description"] == "(Optional)"


def test_only_x_or_none_collapses_and_a_multi_type_union_keeps_every_type():
    """Only `X | None` collapses. A union such as `str | int | float | None` must keep every type, not show
    `type: string` plus a "(Union of: ...)" note, so a spreadsheet cell or a mail recipient list does not
    read as string-only.
    """
    from pydantic import BaseModel

    class Request(BaseModel):
        cell: str | int | float | None = None
        name: str | None = None

    props = _flatten(Request)["properties"]
    assert props["cell"]["anyOf"] == [{"type": "string"}, {"type": "integer"}, {"type": "number"}]
    assert props["cell"]["nullable"] is True and "type" not in props["cell"]
    assert props["name"] == {"type": "string", "nullable": True, "description": "(Optional)"}
