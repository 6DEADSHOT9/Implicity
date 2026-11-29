from implicity_api.models.memory import Consent

CHOICES = ("memory", "deleted_drafts", "state_inference")
ROW_ID = "onboarding"


def get_consent(memory_store) -> dict | None:
    row = memory_store.get(Consent, ROW_ID)
    return None if row is None else {name: row.data[name] for name in CHOICES}


def put_consent(memory_store, body) -> dict:
    """Save the person's one answer. Exactly the three choices, each a boolean."""
    if (
        not isinstance(body, dict)
        or set(body) != set(CHOICES)
        or not all(isinstance(body[name], bool) for name in CHOICES)
    ):
        raise ValueError(
            "Consent is memory, deleted_drafts and state_inference, each true or false"
        )
    memory_store.put(
        Consent(id=ROW_ID, session_id=None, data={name: body[name] for name in CHOICES})
    )
    return {name: body[name] for name in CHOICES}
