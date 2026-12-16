# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""Sphinx configuration for jmapy-submission's documentation."""

import types
import typing
from enum import Enum
from importlib.metadata import version as _version

import sphinx.util.inspect
import sphinx.util.typing
from jmapy.models import ID, Date, UTCDate
from jmapy.orm.base import (
    DictReference,
    ListReference,
    NullDictReference,
    NullListReference,
    NullReference,
    ReferenceBase,
)
from sphinx.application import Sphinx
from sphinx.ext.autodoc import _generate
from sphinx.ext.autodoc._dynamic import _loader, _type_annotations

project = "jmapy-submission"
author = "Nathan Zilora"
release = _version("jmapy-submission")
version = ".".join(release.split(".")[:2])

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.viewcode",
]

# `name` in a docstring links to the object when Sphinx knows it, else is code.
default_role = "py:obj"

# Every directive names :members:, as Sphinx 9 lets a default of "members"
# override a directive's own list.
autodoc_default_options = {
    "undoc-members": True,
    "member-order": "bysource",
    "show-inheritance": True,
}
autodoc_typehints = "signature"
autodoc_class_signature = "separated"
autodoc_preserve_defaults = True

html_theme = "furo"
html_title = f"jmapy-submission {release}"
# Where CI deploys the site: GitHub Pages
html_baseurl = "https://jmapy.github.io/jmapy-submission/"
exclude_patterns = ["_build"]


# Annotations as a reader wants them, as in jmapy's own docs. The aliases print
# by name, not as the Annotated[...] they expand to; and a property of a data
# type, which is a descriptor such as Reference[Self, str], prints as the value
# an object has.
_ALIASES = (
    (ID, "jmapy.models.ID"),
    (Date, "jmapy.models.Date"),
    (UTCDate, "jmapy.models.UTCDate"),
)
_stringify = sphinx.util.typing.stringify_annotation


def _stringify_annotation(
    annotation: object,
    /,
    mode: str = "fully-qualified-except-typing",
    *,
    short_literals: bool = False,
) -> str:
    prefix = "~" if mode == "smart" else ""
    for alias, name in _ALIASES:
        if annotation is alias:
            return prefix + name
    origin = typing.get_origin(annotation)
    if isinstance(origin, type) and issubclass(origin, ReferenceBase):
        args = [
            _stringify_annotation(arg, mode, short_literals=short_literals)
            for arg in typing.get_args(annotation)[1:]
        ]
        if issubclass(origin, DictReference):
            text = f"dict[{', '.join(args)}]"
        elif issubclass(origin, ListReference):
            text = f"list[{args[0]}]"
        else:
            text = args[0]
        nullable = issubclass(
            origin, (NullReference, NullListReference, NullDictReference)
        )
        return f"{text} | None" if nullable else text
    if origin in {typing.Union, types.UnionType}:
        # An argument that takes a result reference, str | Reference[Any, str],
        # would print as str | str: each member once.
        members = dict.fromkeys(
            _stringify_annotation(arg, mode, short_literals=short_literals)
            for arg in typing.get_args(annotation)
        )
        return " | ".join(members)
    return _stringify(annotation, mode, short_literals=short_literals)  # pyright: ignore[reportArgumentType]


# Each module that took the function by name, and Sphinx's own recursion.
for _module in (
    sphinx.util.typing,
    sphinx.util.inspect,
    _generate,
    _loader,
    _type_annotations,
):
    _module.stringify_annotation = _stringify_annotation  # pyright: ignore[reportAttributeAccessIssue]


# Sphinx 9 adds the annotations it reads from source to every class in the module
# of each base of a class it documents, for type comments, which
# jmapy-submission has none of. That puts pydantic.BaseModel's own, as strings,
# on BaseModel, and pydantic then fails to build the next model, as jmapy builds
# one per data type.
_loader._ensure_annotations_from_type_comments = lambda _obj: None  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]


def _skip_member(*args: object) -> bool | None:
    """
    Skip pydantic's model_config, and an enum's __new__.

    Neither is something to call or read: model_config configures the model, and
    the enums are their members, such as UndoStatus.PENDING.
    """
    name, obj = args[2], args[3]
    if name == "model_config" or obj is Enum.__new__:
        return True
    return None


def setup(app: Sphinx) -> None:
    _ = app.connect("autodoc-skip-member", _skip_member)
