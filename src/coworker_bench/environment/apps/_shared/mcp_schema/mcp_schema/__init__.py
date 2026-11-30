"""Flat JSON schemas for MCP tools, shared by every app.

    from mcp_schema import FlatBaseModel, OutputBaseModel, flatten_schema
    from mcp_schema.middleware import FlattenInputSchemas   # needs fastmcp

`FlattenInputSchemas` is imported from its own module so that importing an app's models
(the grader's trigger checks do this) does not need fastmcp.
"""

from .flatten import FlatBaseModel, FlatSchemaGenerator, OutputBaseModel, flatten_schema

__all__ = ["FlatBaseModel", "FlatSchemaGenerator", "OutputBaseModel", "flatten_schema"]
