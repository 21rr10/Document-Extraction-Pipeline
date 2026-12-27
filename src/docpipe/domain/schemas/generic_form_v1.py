"""Extensible v1 schema for scanned forms and handwritten exceptions."""

from __future__ import annotations

from pydantic import Field

from docpipe.domain.models import FrozenModel


class FormField(FrozenModel):
    """Key-value entry extracted from a generic or scanned form."""

    key: str = Field(min_length=1)
    value: str
    page_number: int = Field(ge=1)
    is_handwritten: bool = False


class GenericFormV1(FrozenModel):
    """Version 1 extensible contract for miscellaneous scanned forms."""

    schema_version: str = Field(default="generic_form_v1", pattern=r"^generic_form_v1$")
    form_title: str = Field(min_length=1)
    page_count: int = Field(ge=1)
    fields: tuple[FormField, ...] = ()
