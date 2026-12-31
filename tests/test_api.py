"""Automatic checks of the access rules and of the data.

Run them from the project folder with:  python -m pytest
Pytest runs every function whose name starts with "test_".
"assert" means "this must be true". If it is not, the test fails.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app import database, ingest
from app.main import app

# ---------- Preparation: a separate database, so hospital.db is never touched ----------

TEST_FILE = database.PROJECT_FOLDER / "database" / "test.db"
TEST_FILE.unlink(missing_ok=True)    # delete the test database of the previous run
database.engine = create_engine(f"sqlite:///{TEST_FILE}")
database.create_tables()
connection = database.open_connection()
ingest.run_ingestion(connection, "sample", "test")

# The client sends requests to the API without starting a server
client = TestClient(app)

# Two patients: Anna is "me", Bob is "someone else"
patients = database.read_rows(connection, "SELECT id FROM patients LIMIT 2")
ANNA = patients[0]["id"]
BOB = patients[1]["id"]


def get(path, role, user_id="someone"):
    """Send a GET request with a role, and return the answer."""
    return client.get(path, headers={"X-Role": role, "X-User-Id": user_id})


def post(path, role, body):
    """Send a POST request with a role, and return the answer."""
    return client.post(path, headers={"X-Role": role, "X-User-Id": "someone"}, json=body)


# ---------- Who can read what? ----------

def test_clinician_reads_every_record():
    assert get("/patients", "clinician").status_code == 200
    assert get(f"/patients/{ANNA}", "clinician").status_code == 200
    assert get(f"/patients/{BOB}", "clinician").status_code == 200


def test_data_manager_reads_records_and_quality():
    assert get("/patients", "data_manager").status_code == 200
    assert get(f"/patients/{ANNA}", "data_manager").status_code == 200
    assert get("/quality", "data_manager").status_code == 200


def test_patient_reads_only_their_own_record():
    assert get("/patients", "patient", ANNA).status_code == 403
    for page in ["", "/encounters", "/conditions", "/observations", "/comments"]:
        assert get(f"/patients/{ANNA}{page}", "patient", ANNA).status_code == 200
        assert get(f"/patients/{BOB}{page}", "patient", ANNA).status_code == 403


def test_analyst_reads_only_anonymized_data():
    assert get("/patients", "data_analyst").status_code == 403
    for page in ["", "/encounters", "/conditions", "/observations", "/comments"]:
        assert get(f"/patients/{ANNA}{page}", "data_analyst").status_code == 403
    assert get("/anonymized/patients", "data_analyst").status_code == 200
    assert get("/anonymized/patients", "clinician").status_code == 403


# ---------- Who can add what? ----------

def test_only_clinician_adds_comments():
    comment = {"text": "To be checked at the next visit"}
    path = f"/patients/{ANNA}/comments"
    assert post(path, "clinician", comment).status_code == 201
    assert post(path, "patient", comment).status_code == 403
    assert post(path, "data_manager", comment).status_code == 403
    assert post(path, "data_analyst", comment).status_code == 403


def test_only_data_manager_registers_patients():
    patient = {"first_name": "Marie", "last_name": "Durand", "gender": "female", "birth_date": "1990-05-21"}
    assert post("/patients", "clinician", patient).status_code == 403
    assert post("/patients", "patient", patient).status_code == 403
    assert post("/patients", "data_analyst", patient).status_code == 403
    assert post("/patients", "data_manager", patient).status_code == 201
    assert post("/patients", "data_manager", patient).status_code == 409    # already registered


def test_other_error_codes():
    assert client.get("/patients").status_code == 401                       # no role given
    assert get("/patients/unknown", "clinician").status_code == 404         # no such patient
    assert post("/patients", "data_manager", {}).status_code == 422         # empty form
    assert client.delete(f"/patients/{ANNA}").status_code == 405            # deleting does not exist


# ---------- Is the data safe? ----------

def test_loading_twice_adds_nothing():
    summary = ingest.run_ingestion(connection, "sample", "test")
    assert summary["added"] == 0


def test_original_value_is_never_overwritten():
    original = database.read_one(connection, "SELECT * FROM observations WHERE value_number IS NOT NULL")
    changed = original.copy()
    changed["value_number"] = 999999
    assert ingest.save_row(connection, "observations", changed) == "conflict"

    saved = database.read_one(connection, "SELECT * FROM observations WHERE id = :id", {"id": original["id"]})
    assert saved["value_number"] == original["value_number"]


def test_database_refuses_to_delete():
    # The test succeeds only if the database answers with an error
    with pytest.raises(IntegrityError):
        connection.execute(text("DELETE FROM observations"))


def test_anonymized_data_has_no_identity():
    first_patient = get("/anonymized/patients", "data_analyst").json()[0]
    assert list(first_patient) == ["patient_code", "gender", "age_group"]
