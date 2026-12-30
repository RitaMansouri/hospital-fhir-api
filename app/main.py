"""The REST API. Start it from the project folder with:
    uvicorn app.main:app --reload
Then open http://127.0.0.1:8000/docs
"""

import uuid
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query

from app import anonymize, ingest, models
from app.database import create_tables, get_connection, insert_row, read_one, read_rows
from app.security import Role, User, check_can_read_record, check_role, get_current_user

# Text shown at the top of the /docs page. It is written in Markdown: **bold**, | table |
DESCRIPTION = """
Each hospital user gets the data they need, and nothing more.

### Who can do what?

| Role | Can do | Cannot do |
| --- | --- | --- |
| `clinician` | Read every record, add comments | Change or delete clinical data |
| `patient` | Read their own record | See another patient, add anything |
| `data_manager` | Read records, register patients, load files, check data quality | Overwrite clinical data |
| `data_analyst` | Read anonymized data | See who the patients are |

### How to test

1. Open an endpoint below and choose a role in `x-role`.
2. Type any name in `x-user-id`. For the role `patient`, use the patient's own id.
3. Click **Execute** and look at the code in the response.

### Error codes

| Code | Meaning |
| --- | --- |
| 401 | The role or the user id is missing |
| 403 | Access denied for this role |
| 404 | This record does not exist |
| 409 | This patient is already registered |
| 422 | The data sent is not valid |

**Clinical data can never be modified or deleted.** To correct something, add a comment.
"""

# The groups of endpoints, in the order of the page
GROUPS = [
    {"name": "Patient records", "description": "Read patients, visits, diagnoses (SNOMED CT) and measurements (LOINC)"},
    {"name": "Comments", "description": "Add information to a record without changing it"},
    {"name": "Data management", "description": "Register patients, load the FHIR files and check data quality"},
    {"name": "Anonymized data", "description": "Data for dashboards, without names, ids or exact dates"},
]

# Display settings of the page
PAGE_SETTINGS = {
    "tryItOutEnabled": True,            # the fields are ready to fill, without clicking "Try it out"
    "defaultModelsExpandDepth": -1,     # hide the technical list of models at the bottom
    "displayRequestDuration": True,     # show how long each request takes
}

create_tables()
app = FastAPI(
    title="Hospital data API",
    summary="From FHIR files to safe access for each role",
    description=DESCRIPTION,
    version="1.0.0",
    openapi_tags=GROUPS,
    swagger_ui_parameters=PAGE_SETTINGS,
)

# Shortcuts: what FastAPI prepares for us before running an endpoint
CurrentUser = Annotated[User, Depends(get_current_user)]
Connection = Annotated[object, Depends(get_connection)]
Limit = Annotated[int, Query(ge=1, le=1000, description="Maximum number of results")]
Offset = Annotated[int, Query(ge=0, description="Number of results to skip")]

# Error codes shown in the documentation
ACCESS_ERRORS = {
    401: {"description": "The headers X-Role and X-User-Id are missing"},
    403: {"description": "Access denied: your role is not allowed to do this"},
}
RECORD_ERRORS = {**ACCESS_ERRORS, 404: {"description": "This record does not exist"}}


def find_patient(connection, patient_id):
    """Return the patient, or stop with 404."""
    patient = read_one(connection, "SELECT * FROM patients WHERE id = :id", {"id": patient_id})
    if patient is None:
        raise HTTPException(status_code=404, detail="Patient not found.")
    return patient


# ---------- Patient records ----------

@app.get("/patients", tags=["Patient records"], response_model=list[models.Patient], responses=ACCESS_ERRORS)
def list_patients(user: CurrentUser, connection: Connection, limit: Limit = 50, offset: Offset = 0):
    """List the patients in alphabetical order. **Allowed:** clinician, data_manager."""
    check_role(user, Role.clinician, Role.data_manager)
    return read_rows(
        connection,
        "SELECT * FROM patients ORDER BY last_name, first_name, id LIMIT :limit OFFSET :offset",
        {"limit": limit, "offset": offset},
    )


@app.get("/patients/{patient_id}", tags=["Patient records"], response_model=models.Patient, responses=RECORD_ERRORS)
def get_patient(patient_id: str, user: CurrentUser, connection: Connection):
    """Show one patient. **Allowed:** clinician, data_manager, and the patient themselves."""
    check_can_read_record(user, patient_id)
    return find_patient(connection, patient_id)


@app.get("/patients/{patient_id}/encounters", tags=["Patient records"],
         response_model=list[models.Encounter], responses=RECORD_ERRORS)
def get_encounters(patient_id: str, user: CurrentUser, connection: Connection,
                   limit: Limit = 100, offset: Offset = 0):
    """List the visits and stays of a patient, newest first.
    **Allowed:** clinician, data_manager, and the patient themselves."""
    check_can_read_record(user, patient_id)
    find_patient(connection, patient_id)
    return read_rows(
        connection,
        "SELECT *, class AS encounter_class FROM encounters WHERE patient_id = :patient_id "
        "ORDER BY start_date DESC, id LIMIT :limit OFFSET :offset",
        {"patient_id": patient_id, "limit": limit, "offset": offset},
    )


@app.get("/patients/{patient_id}/conditions", tags=["Patient records"],
         response_model=list[models.Condition], responses=RECORD_ERRORS)
def get_conditions(patient_id: str, user: CurrentUser, connection: Connection,
                   limit: Limit = 100, offset: Offset = 0):
    """List the diagnoses of a patient (SNOMED CT codes), newest first.
    **Allowed:** clinician, data_manager, and the patient themselves."""
    check_can_read_record(user, patient_id)
    find_patient(connection, patient_id)
    return read_rows(
        connection,
        "SELECT * FROM conditions WHERE patient_id = :patient_id "
        "ORDER BY start_date DESC, id LIMIT :limit OFFSET :offset",
        {"patient_id": patient_id, "limit": limit, "offset": offset},
    )


@app.get("/patients/{patient_id}/observations", tags=["Patient records"],
         response_model=list[models.Observation], responses=RECORD_ERRORS)
def get_observations(
    patient_id: str, user: CurrentUser, connection: Connection,
    code: Annotated[str | None, Query(description="LOINC code, for example 8302-2 (height) "
                                                  "or 55284-4 (blood pressure)")] = None,
    limit: Limit = 100, offset: Offset = 0,
):
    """List the measurements of a patient (LOINC codes), newest first. Use `code` to keep only one type.
    **Allowed:** clinician, data_manager, and the patient themselves."""
    check_can_read_record(user, patient_id)
    find_patient(connection, patient_id)

    sql = "SELECT * FROM observations WHERE patient_id = :patient_id"
    values = {"patient_id": patient_id, "limit": limit, "offset": offset}
    if code is not None:
        sql += " AND (code = :code OR panel_code = :code)"
        values["code"] = code
    sql += " ORDER BY date DESC, id LIMIT :limit OFFSET :offset"
    return read_rows(connection, sql, values)


# ---------- Comments ----------

@app.get("/patients/{patient_id}/comments", tags=["Comments"],
         response_model=list[models.Comment], responses=RECORD_ERRORS)
def get_comments(patient_id: str, user: CurrentUser, connection: Connection):
    """List the comments on a record, oldest first.
    **Allowed:** clinician, data_manager, and the patient themselves."""
    check_can_read_record(user, patient_id)
    find_patient(connection, patient_id)
    # rowid is the hidden line number of SQLite: it follows the order of insertion
    return read_rows(
        connection, "SELECT * FROM comments WHERE patient_id = :patient_id ORDER BY rowid",
        {"patient_id": patient_id},
    )


@app.post("/patients/{patient_id}/comments", tags=["Comments"], status_code=201,
          response_model=models.Comment, responses=RECORD_ERRORS)
def add_comment(patient_id: str, comment: models.NewComment, user: CurrentUser, connection: Connection):
    """Add a comment to a record. A comment can never be changed afterwards.
    **Allowed:** clinician only."""
    check_role(user, Role.clinician)
    find_patient(connection, patient_id)

    if comment.target_type == "patient":
        target_id = patient_id
    else:
        # The target must exist AND belong to this patient
        target_id = comment.target_id
        table = {"encounter": "encounters", "condition": "conditions",
                 "observation": "observations"}[comment.target_type]
        target = read_one(
            connection, f"SELECT id FROM {table} WHERE id = :id AND patient_id = :patient_id",
            {"id": target_id, "patient_id": patient_id},
        )
        if target is None:
            raise HTTPException(status_code=404, detail=f"This patient has no {comment.target_type} with this id.")

    comment_id = str(uuid.uuid4())
    insert_row(connection, "comments", {
        "id": comment_id,
        "patient_id": patient_id,
        "target_type": comment.target_type,
        "target_id": target_id,
        "text": comment.text,
        "created_by": user.user_id,
        "created_role": user.role.value,
    })
    connection.commit()
    return read_one(connection, "SELECT * FROM comments WHERE id = :id", {"id": comment_id})


# ---------- Data management ----------

@app.post("/patients", tags=["Data management"], status_code=201, response_model=models.Patient,
          responses={**ACCESS_ERRORS, 409: {"description": "This patient is already registered"}})
def register_patient(patient: models.NewPatient, user: CurrentUser, connection: Connection):
    """Register a new patient. The server creates the id. **Allowed:** data_manager only."""
    check_role(user, Role.data_manager)
    if patient.birth_date > date.today():
        raise HTTPException(status_code=422, detail="The birth date is in the future.")

    duplicate = read_one(
        connection,
        "SELECT id FROM patients WHERE lower(first_name) = lower(:first_name) "
        "AND lower(last_name) = lower(:last_name) AND birth_date = :birth_date",
        {"first_name": patient.first_name, "last_name": patient.last_name,
         "birth_date": str(patient.birth_date)},
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="A patient with this name and birth date already exists.")

    patient_id = str(uuid.uuid4())
    insert_row(connection, "patients", {
        "id": patient_id,
        "first_name": patient.first_name,
        "last_name": patient.last_name,
        "gender": patient.gender,
        "birth_date": str(patient.birth_date),
        "city": patient.city,
        "created_by": user.user_id,
        "created_role": user.role.value,
    })
    connection.commit()
    return find_patient(connection, patient_id)


@app.post("/ingestion", tags=["Data management"], responses=ACCESS_ERRORS)
def start_ingestion(user: CurrentUser, connection: Connection, folder: Literal["sample", "full"] = "sample"):
    """Run the ETL pipeline on a data folder. Existing records are never overwritten:
    a difference is reported as a conflict. **Allowed:** data_manager only."""
    check_role(user, Role.data_manager)
    return ingest.run_ingestion(connection, folder, user.user_id)


@app.get("/quality", tags=["Data management"], responses=ACCESS_ERRORS)
def get_quality_report(user: CurrentUser, connection: Connection):
    """Show the size of each table, the missing values, the problems found and the last pipeline runs.
    **Allowed:** data_manager only."""
    check_role(user, Role.data_manager)

    table_sizes = {}
    for table in ["patients", "encounters", "conditions", "observations", "comments"]:
        table_sizes[table] = read_one(connection, f"SELECT COUNT(*) AS total FROM {table}")["total"]

    # Empty cells are counted but never filled in: we do not invent medical data
    missing_values = {}
    for table, column in [("encounters", "end_date"), ("conditions", "end_date"), ("observations", "value_number")]:
        missing_values[f"{table}.{column}"] = read_one(
            connection, f"SELECT COUNT(*) AS total FROM {table} WHERE {column} IS NULL")["total"]

    return {
        "table_sizes": table_sizes,
        "missing_values": missing_values,
        "issue_counts": read_rows(connection, "SELECT issue_type, table_name, COUNT(*) AS total "
                                              "FROM quality_issues GROUP BY issue_type, table_name"),
        "latest_issues": read_rows(connection, "SELECT * FROM quality_issues ORDER BY id DESC LIMIT 20"),
        "latest_runs": read_rows(connection, "SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 5"),
    }


# ---------- Anonymized data ----------

@app.get("/anonymized/patients", tags=["Anonymized data"],
         response_model=list[models.AnonymousPatient], responses=ACCESS_ERRORS)
def get_anonymized_patients(user: CurrentUser, connection: Connection, limit: Limit = 100, offset: Offset = 0):
    """List patients without identity: a code, the gender and an age group.
    **Allowed:** data_analyst only."""
    check_role(user, Role.data_analyst)
    patients = anonymize.get_anonymous_patients(connection).values()
    patients = sorted(patients, key=lambda patient: patient["patient_code"])
    return patients[offset:offset + limit]


@app.get("/anonymized/observations", tags=["Anonymized data"],
         response_model=list[models.AnonymousObservation], responses=RECORD_ERRORS)
def get_anonymized_observations(
    user: CurrentUser, connection: Connection,
    code: Annotated[str, Query(description="LOINC code, for example 8302-2 (height)")],
    limit: Limit = 100, offset: Offset = 0,
):
    """List all the numeric values of one measurement, without identity.
    **Allowed:** data_analyst only."""
    check_role(user, Role.data_analyst)
    observations = anonymize.get_anonymous_observations(connection, code)
    if not observations:
        raise HTTPException(status_code=404, detail="No data can be shared for this code.")
    return observations[offset:offset + limit]


@app.get("/anonymized/conditions", tags=["Anonymized data"],
         response_model=list[models.ConditionCount], responses=ACCESS_ERRORS)
def get_anonymized_conditions(user: CurrentUser, connection: Connection):
    """Count the patients per diagnosis. Diagnoses with fewer than 5 patients are hidden.
    **Allowed:** data_analyst only."""
    check_role(user, Role.data_analyst)
    return read_rows(
        connection,
        "SELECT code, code_label, COUNT(DISTINCT patient_id) AS number_of_patients FROM conditions "
        "GROUP BY code, code_label HAVING COUNT(DISTINCT patient_id) >= :minimum "
        "ORDER BY number_of_patients DESC", {"minimum": anonymize.MINIMUM_GROUP_SIZE},
    )
