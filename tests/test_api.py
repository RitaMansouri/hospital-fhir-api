"""Automatic checks. Run them from the project folder with:  python -m pytest

They use a temporary database, so hospital.db is never touched.
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from app import database, ingest
from app.main import app

client = TestClient(app)

ANALYST = {"X-Role": "data_analyst", "X-User-Id": "analyst1"}
CLINICIAN = {"X-Role": "clinician", "X-User-Id": "dr_martin"}
MANAGER = {"X-Role": "data_manager", "X-User-Id": "kenza"}


@pytest.fixture(scope="module", autouse=True)
def test_database(tmp_path_factory):
    """Before the tests: fill a temporary database with the sample files."""
    original_engine = database.engine
    database.engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('database') / 'test.db'}")
    database.create_tables()
    connection = database.open_connection()
    ingest.run_ingestion(connection, "sample", "test")
    yield connection
    connection.close()
    database.engine = original_engine


def get_two_patient_ids():
    patients = client.get("/patients", headers=CLINICIAN).json()
    return patients[0]["id"], patients[1]["id"]


# Each line: who, method, path, expected code. "own" and "other" are patient ids.
@pytest.mark.parametrize("role, method, path, expected", [
    ("clinician", "GET", "/patients", 200),
    ("patient", "GET", "/patients", 403),
    ("data_manager", "GET", "/patients", 200),
    ("data_analyst", "GET", "/patients", 403),

    ("clinician", "GET", "/patients/own", 200),
    ("patient", "GET", "/patients/own", 200),
    ("patient", "GET", "/patients/other", 403),
    ("data_manager", "GET", "/patients/own", 200),
    ("data_analyst", "GET", "/patients/own", 403),

    ("clinician", "GET", "/patients/own/encounters", 200),
    ("patient", "GET", "/patients/own/encounters", 200),
    ("patient", "GET", "/patients/other/encounters", 403),
    ("data_manager", "GET", "/patients/own/encounters", 200),
    ("data_analyst", "GET", "/patients/own/encounters", 403),

    ("clinician", "GET", "/patients/own/conditions", 200),
    ("patient", "GET", "/patients/own/conditions", 200),
    ("patient", "GET", "/patients/other/conditions", 403),
    ("data_manager", "GET", "/patients/own/conditions", 200),
    ("data_analyst", "GET", "/patients/own/conditions", 403),

    ("clinician", "GET", "/patients/own/observations?code=8302-2", 200),
    ("patient", "GET", "/patients/own/observations?code=8302-2", 200),
    ("patient", "GET", "/patients/other/observations?code=8302-2", 403),
    ("data_manager", "GET", "/patients/own/observations?code=8302-2", 200),
    ("data_analyst", "GET", "/patients/own/observations?code=8302-2", 403),

    ("clinician", "GET", "/patients/own/comments", 200),
    ("patient", "GET", "/patients/own/comments", 200),
    ("patient", "GET", "/patients/other/comments", 403),
    ("data_manager", "GET", "/patients/own/comments", 200),
    ("data_analyst", "GET", "/patients/own/comments", 403),

    ("clinician", "POST", "/patients/own/comments", 201),
    ("patient", "POST", "/patients/own/comments", 403),
    ("data_manager", "POST", "/patients/own/comments", 403),
    ("data_analyst", "POST", "/patients/own/comments", 403),

    ("clinician", "POST", "/ingestion", 403),
    ("patient", "POST", "/ingestion", 403),
    ("data_analyst", "POST", "/ingestion", 403),
    ("clinician", "GET", "/quality", 403),
    ("data_manager", "GET", "/quality", 200),

    ("data_analyst", "GET", "/anonymized/patients", 200),
    ("clinician", "GET", "/anonymized/patients", 403),
    ("data_analyst", "GET", "/anonymized/observations?code=8302-2", 200),
    ("patient", "GET", "/anonymized/observations?code=8302-2", 403),
    ("data_analyst", "GET", "/anonymized/conditions", 200),
    ("data_manager", "GET", "/anonymized/conditions", 403),
])
def test_permissions(role, method, path, expected):
    own_id, other_id = get_two_patient_ids()
    path = path.replace("own", own_id).replace("other", other_id)
    headers = {"X-Role": role, "X-User-Id": own_id}
    body = {"text": "Test comment"} if method == "POST" else None
    assert client.request(method, path, headers=headers, json=body).status_code == expected


@pytest.mark.parametrize("role, expected", [
    ("data_manager", 201), ("data_manager", 409),    # the second time, the patient already exists
    ("clinician", 403), ("patient", 403), ("data_analyst", 403),
])
def test_register_patient(role, expected):
    patient = {"first_name": "Marie", "last_name": "Durand", "gender": "female", "birth_date": "1990-05-21"}
    answer = client.post("/patients", json=patient, headers={"X-Role": role, "X-User-Id": "someone"})
    assert answer.status_code == expected
    if expected == 201:
        assert answer.json()["created_by"] == "someone"
        assert answer.json()["created_role"] == "data_manager"


def test_other_error_codes():
    own_id, other_id = get_two_patient_ids()
    assert client.get("/patients").status_code == 401
    assert client.get("/patients/unknown", headers=CLINICIAN).status_code == 404
    assert client.post("/patients", json={"first_name": "A"}, headers=MANAGER).status_code == 422
    assert client.delete(f"/patients/{own_id}", headers=MANAGER).status_code == 405

    # A comment cannot point to the encounter of another patient
    encounter = client.get(f"/patients/{other_id}/encounters", headers=CLINICIAN).json()[0]
    comment = {"text": "Wrong patient", "target_type": "encounter", "target_id": encounter["id"]}
    assert client.post(f"/patients/{own_id}/comments", json=comment, headers=CLINICIAN).status_code == 404


def test_blood_pressure_has_two_values(test_database):
    row = database.read_one(test_database, "SELECT patient_id FROM observations WHERE panel_code = '55284-4'")
    answer = client.get(f"/patients/{row['patient_id']}/observations?code=55284-4&limit=2", headers=CLINICIAN)
    assert {item["code"] for item in answer.json()} == {"8480-6", "8462-4"}


def test_database_refuses_changes(test_database):
    for table in ["patients", "encounters", "conditions", "observations"]:
        with pytest.raises(IntegrityError, match="append-only"):
            test_database.execute(text(f"UPDATE {table} SET id = 'x'"))
        with pytest.raises(IntegrityError, match="append-only"):
            test_database.execute(text(f"DELETE FROM {table}"))
    test_database.rollback()


def test_unknown_patient_is_rejected(test_database):
    """The foreign key refuses an encounter whose patient does not exist."""
    row = {"id": "e1", "patient_id": "nobody", "code": "1", "code_system": "x", "code_label": "x",
           "start_date": "2020-01-01"}
    assert ingest.save_row(test_database, "encounters", row) == "rejected"
    test_database.rollback()


def test_second_ingestion_adds_nothing(test_database):
    summary = ingest.run_ingestion(test_database, "sample", "test")
    assert summary["added"] == 0
    assert summary["conflict"] == 0


def test_changed_file_is_a_conflict(test_database, tmp_path, monkeypatch):
    """A file arrives again with a different value: the original must stay."""
    file = sorted((ingest.DATA_FOLDER / "sample").glob("*.json"))[0]
    bundle = json.loads(file.read_text(encoding="utf-8"))
    for entry in bundle["entry"]:
        if "valueQuantity" in entry["resource"]:
            observation = entry["resource"]
            original_value = observation["valueQuantity"]["value"]
            observation["valueQuantity"]["value"] = 999999
            break
    (tmp_path / "changed").mkdir()
    (tmp_path / "changed" / "file.json").write_text(json.dumps(bundle), encoding="utf-8")
    (tmp_path / "changed" / "broken.json").write_text("this is not JSON", encoding="utf-8")
    monkeypatch.setattr(ingest, "DATA_FOLDER", tmp_path)

    summary = ingest.run_ingestion(test_database, "changed", "test")
    assert summary["conflict"] == 1
    assert summary["files_read"] == 1    # the broken file is reported, not loaded
    saved = database.read_one(test_database, "SELECT value_number FROM observations WHERE id = :id",
                              {"id": observation["id"]})
    assert saved["value_number"] == original_value


def test_anonymized_data_has_no_identity(test_database):
    patients = client.get("/anonymized/patients", headers=ANALYST).json()
    assert len(patients) >= 5
    assert set(patients[0]) == {"patient_code", "gender", "age_group"}

    text = client.get("/anonymized/observations?code=8302-2&limit=1000", headers=ANALYST).text
    for row in database.read_rows(test_database, "SELECT id, last_name FROM patients"):
        assert row["id"] not in text
        assert row["last_name"] not in text

    # Text answers such as HIV status (55277-8) are never shared
    assert client.get("/anonymized/observations?code=55277-8", headers=ANALYST).status_code == 404
