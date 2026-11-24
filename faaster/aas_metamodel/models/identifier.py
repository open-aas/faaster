"""Represents an identifier string that distinguishes one entity from another in a given domain."""

from typing import Annotated, Union
from pydantic import UUID4, AnyUrl, BeforeValidator
from faaster.aas_metamodel.exceptions import InvalidFieldException
from faaster.aas_metamodel.models.constrained_string import ConstrainedString

IDENTIFIER_MAX_LENGTH = 2048


def _check_length(value):
    """Identifier is a string of 1 to 2048 characters (V3.2), whichever form it parses into."""
    if isinstance(value, str) and not 1 <= len(value) <= IDENTIFIER_MAX_LENGTH:
        raise InvalidFieldException(
            detail=f"Identifier must have 1 to {IDENTIFIER_MAX_LENGTH} characters, got {len(value)}."
        )
    return value


# Represents an identifier string that distinguishes one entity from another in a given domain.
Identifier = Annotated[Union[AnyUrl, UUID4, ConstrainedString], BeforeValidator(_check_length)]
