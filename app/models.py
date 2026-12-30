"""Shape of the data that enters and leaves the API.

FastAPI uses these classes to check the data (422 if it is wrong)
and to write the documentation at /docs.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


# ---------- What users send ----------

class NewPatient(BaseModel):
    first_name: str = Field(min_length=1, max_length=100, examples=["Marie"])
    last_name: str = Field(min_length=1, max_length=100, examples=["Durand"])
    gender: Literal["male", "female", "other", "unknown"] = Field(description="The four values allowed by FHIR")
    birth_date: date = Field(examples=["1990-05-21"])
    city: str | None = Field(default=None, examples=["Paris"])


class NewComment(BaseModel):
    text: str = Field(min_length=1, max_length=2000, examples=["Value to be checked at the next visit."])
    target_type: Literal["patient", "encounter", "condition", "observation"] = Field(
        default="patient", description="What the comment is about")
    target_id: str | None = Field(
        default=None, description="Id of the encounter, condition or observation. Not needed for 'patient'.",
        examples=[None])


# ---------- What the API answers ----------

class Patient(BaseModel):
    id: str
    first_name: str
    last_name: str
    gender: str
    birth_date: str
    death_date: str | None
    city: str | None
    created_by: str
    created_role: str
    created_at: str


class Encounter(BaseModel):
    id: str
    patient_id: str
    encounter_class: str | None = Field(description="AMB = ambulatory, EMER = emergency, IMP = inpatient")
    code: str = Field(description="SNOMED CT code of the type of visit")
    code_system: str
    code_label: str
    start_date: str
    end_date: str | None


class Condition(BaseModel):
    id: str
    patient_id: str
    encounter_id: str
    code: str = Field(description="SNOMED CT code of the diagnosis")
    code_system: str
    code_label: str
    status: str | None
    start_date: str
    end_date: str | None


class Observation(BaseModel):
    id: str
    patient_id: str
    encounter_id: str
    panel_code: str | None = Field(description="LOINC code of the group, for example 55284-4 for blood pressure")
    code: str = Field(description="LOINC code of the measurement")
    code_system: str
    code_label: str
    date: str
    value_number: float | None
    unit: str | None
    value_text: str | None


class Comment(BaseModel):
    id: str
    patient_id: str
    target_type: str
    target_id: str
    text: str
    created_by: str
    created_role: str
    created_at: str


class AnonymousPatient(BaseModel):
    patient_code: str = Field(description="Code that replaces the real id. It changes when the API restarts.")
    gender: str
    age_group: str


class AnonymousObservation(AnonymousPatient):
    code: str
    code_label: str
    month: str
    value: float
    unit: str | None


class ConditionCount(BaseModel):
    code: str
    code_label: str
    number_of_patients: int
