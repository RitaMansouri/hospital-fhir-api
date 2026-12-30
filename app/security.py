"""Role based access control: who is calling, and what are they allowed to do?

Real authentication (passwords, tokens) is out of scope for this project.
The caller simply announces who they are with two HTTP headers:
    X-Role:     clinician, patient, data_manager or data_analyst
    X-User-Id:  their identifier (for a patient, it is their patient id)
"""

from enum import Enum
from typing import Annotated

from fastapi import Header, HTTPException


class Role(str, Enum):
    clinician = "clinician"
    patient = "patient"
    data_manager = "data_manager"
    data_analyst = "data_analyst"


class User:
    def __init__(self, user_id, role):
        self.user_id = user_id
        self.role = role


def get_current_user(
    x_role: Annotated[Role | None, Header(description="Your role")] = None,
    x_user_id: Annotated[str | None, Header(description="Your identifier. A patient uses their patient id.")] = None,
):
    """Read the two headers. FastAPI calls this before each endpoint."""
    if x_role is None or not x_user_id:
        raise HTTPException(status_code=401, detail="Please send the X-Role and X-User-Id headers.")
    return User(x_user_id, x_role)


def check_role(user, *allowed_roles):
    """Stop with 403 if the user's role is not in the allowed list."""
    if user.role not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied: the role '{user.role.value}' cannot do this.",
        )


def check_can_read_record(user, patient_id):
    """Clinicians and data managers read every record, patients only their own."""
    check_role(user, Role.clinician, Role.data_manager, Role.patient)
    if user.role == Role.patient and user.user_id != patient_id:
        raise HTTPException(status_code=403, detail="Access denied: you can only read your own record.")
