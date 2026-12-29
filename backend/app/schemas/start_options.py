"""The options a person decides when a Bambu printer starts a project."""

from typing import Annotated

from printstash_core.printers.bambu_start_options import StartOption
from pydantic import Field, StrictBool

StartOptions = Annotated[
    dict[StartOption, StrictBool],
    Field(description="Leave an option out to let the printer decide it."),
]
