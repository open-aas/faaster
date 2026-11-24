"""The value of a Qualifiable element may be further qualified by one or more qualifiers."""

from typing import List, Optional
from pydantic import field_validator
from faaster.aas_metamodel.dto import DTO
from faaster.aas_metamodel.exceptions import InvalidFieldException
from faaster.aas_metamodel.models.qualifier import Qualifier


class Qualifiable(DTO):
    """The value of a Qualifiable element may be further qualified by one or more qualifiers.

    :param qualifiers: Additional qualification of a qualifiable element.
    """

    qualifiers: Optional[List[Qualifier]] = []

    @field_validator("qualifiers")
    @classmethod
    def check_unique_qualifier_types(cls, value):
        """Constraint AASd-021: only one qualifier with the same Qualifier/type."""
        seen = set()
        for qualifier in value or []:
            if qualifier.type in seen:
                raise InvalidFieldException(
                    detail=f"Duplicate Qualifier/type '{qualifier.type}': every qualifiable "
                    "shall only have one qualifier with the same type (Constraint AASd-021)."
                )
            seen.add(qualifier.type)
        return value
