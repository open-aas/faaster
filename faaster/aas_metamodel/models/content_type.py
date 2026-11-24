"""Represents a content type as defined in RFC2046."""

from typing import Annotated
from pydantic import StringConstraints
from faaster.aas_metamodel.models.constrained_string import AASD_130_REGEX

# ContentType is a string of 1 to 128 characters (V3.2 Primitive Data Types).
ContentType = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=AASD_130_REGEX)]
