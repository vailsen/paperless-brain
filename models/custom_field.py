from typing import Any, Optional

from pydantic import BaseModel


class FieldValue(BaseModel):
    """One Paperless custom field on one document, its definition merged in.

    `value` is what the API holds (a select's option id, a document link's id
    list, money as "EUR12.50"); `display` is what a person reads
    (`services.custom_fields.display`). An instance whose value is None is
    kept: "attached but empty" is information for the field rules.
    """

    field_id: int
    name: str
    data_type: str = "string"
    value: Optional[Any] = None
    display: str = ""

    @property
    def empty(self) -> bool:
        return self.value is None or self.value == "" or self.value == []
