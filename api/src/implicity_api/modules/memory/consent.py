from implicity_contracts.generated import Consent as ConsentChoices
from pydantic import ValidationError

from implicity_api.models.memory import Consent

ROW_ID = "onboarding"


def get_consent(memory_store) -> dict | None:
    row = memory_store.get(Consent, ROW_ID)
    return None if row is None else ConsentChoices.model_validate(row.data).model_dump()


def put_consent(memory_store, body) -> dict:
    """Save the person's one answer, checked against the shared Consent schema."""
    try:
        choices = ConsentChoices.model_validate(body).model_dump()
    except ValidationError as error:
        raise ValueError(
            "Consent is memory, deleted_drafts and state_inference, each true or false"
        ) from error
    memory_store.put(Consent(id=ROW_ID, session_id=None, data=choices))
    return choices
