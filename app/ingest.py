"""ETL pipeline: Extract the FHIR files, Transform them into rows, Load the rows.

Run it from the project folder:
    python -m app.ingest sample     (the 40 patients included in the project)
    python -m app.ingest full       (the complete dataset, placed in data/full)
"""

import json
import sys

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import database

DATA_FOLDER = database.PROJECT_FOLDER / "data"

# Lowest and highest believable value for some LOINC codes.
# A value outside the range is kept as received, but reported.
PLAUSIBLE_RANGES = {
    "8302-2": (20, 250),    # body height, cm
    "29463-7": (0.5, 400),  # body weight, kg
    "39156-5": (10, 80),    # body mass index, kg/m2
    "8480-6": (50, 300),    # systolic blood pressure, mm[Hg]
    "8462-4": (20, 200),    # diastolic blood pressure, mm[Hg]
    "8331-1": (30, 45),     # oral temperature, Cel
    "38483-4": (0.1, 25),   # creatinine, mg/dL
    "2885-2": (2, 15),      # total protein, g/dL
}


# ---------- EXTRACT: read the JSON files ----------

def read_bundle(file_path):
    """Read one FHIR bundle and group its resources by type."""
    with open(file_path, encoding="utf-8") as file:
        bundle = json.load(file)

    resources = {"Patient": [], "Encounter": [], "Condition": [], "Observation": []}
    for entry in bundle["entry"]:
        resource = entry["resource"]
        resource_type = resource["resourceType"]
        if resource_type in resources:
            resources[resource_type].append(resource)
    return resources


# ---------- TRANSFORM: turn nested JSON into flat rows ----------

def read_code(concept):
    """Return the code, the coding system and the label of a FHIR concept."""
    coding = concept.get("coding", [{}])[0]
    return coding.get("code"), coding.get("system"), coding.get("display")


def read_reference(resource, name):
    """Turn {"reference": "urn:uuid:123"} into "123"."""
    reference = resource.get(name, {}).get("reference", "")
    return reference.replace("urn:uuid:", "")


def make_patient_row(patient, user_id):
    name = patient["name"][0]
    address = patient.get("address", [{}])[0]
    return {
        "id": patient["id"],
        "first_name": " ".join(name["given"]),
        "last_name": name["family"],
        "gender": patient["gender"],
        "birth_date": patient["birthDate"],
        "death_date": patient.get("deceasedDateTime"),
        "city": address.get("city"),
        "created_by": user_id,
        "created_role": "data_manager",
    }


def make_encounter_row(encounter):
    code, system, label = read_code(encounter["type"][0])
    period = encounter.get("period", {})
    return {
        "id": encounter["id"],
        "patient_id": read_reference(encounter, "subject"),
        "class": encounter.get("class", {}).get("code"),
        "code": code,
        "code_system": system,
        "code_label": label,
        "start_date": period.get("start"),
        "end_date": period.get("end"),
    }


def make_condition_row(condition):
    code, system, label = read_code(condition.get("code", {}))
    status, _, _ = read_code(condition.get("clinicalStatus", {}))
    return {
        "id": condition["id"],
        "patient_id": read_reference(condition, "subject"),
        "encounter_id": read_reference(condition, "encounter"),
        "code": code,
        "code_system": system,
        "code_label": label,
        "status": status,
        "start_date": condition.get("onsetDateTime"),
        "end_date": condition.get("abatementDateTime"),
    }


def make_observation_row(observation, measure, row_id, panel_code):
    """Build one row. "measure" is the part of the JSON that holds the value."""
    code, system, label = read_code(measure.get("code", {}))
    quantity = measure.get("valueQuantity", {})

    # The value is either a number, a sentence, or a coded answer
    value_text = measure.get("valueString")
    if "valueCodeableConcept" in measure:
        _, _, value_text = read_code(measure["valueCodeableConcept"])

    return {
        "id": row_id,
        "patient_id": read_reference(observation, "subject"),
        "encounter_id": read_reference(observation, "encounter"),
        "panel_code": panel_code,
        "code": code,
        "code_system": system,
        "code_label": label,
        "date": observation.get("effectiveDateTime"),
        "value_number": quantity.get("value"),
        "unit": quantity.get("unit"),
        "value_text": value_text,
    }


def make_observation_rows(observation):
    """Return a list, because one FHIR observation can hold several measures."""
    # Simple case: one observation = one value
    if "component" not in observation:
        return [make_observation_row(observation, observation, observation["id"], None)]

    # Blood pressure: one observation = systolic + diastolic, so two rows
    panel_code, _, _ = read_code(observation.get("code", {}))
    rows = []
    for component in observation["component"]:
        component_code, _, _ = read_code(component.get("code", {}))
        row_id = f"{observation['id']}_{component_code}"
        rows.append(make_observation_row(observation, component, row_id, panel_code))
    return rows


# ---------- LOAD: write the rows, never overwrite ----------

def report_issue(connection, issue_type, table, record_id, details):
    """Write a data quality problem (ignored if it was already reported)."""
    connection.execute(
        text("INSERT OR IGNORE INTO quality_issues (issue_type, table_name, record_id, details) "
             "VALUES (:issue_type, :table_name, :record_id, :details)"),
        {"issue_type": issue_type, "table_name": table, "record_id": record_id, "details": details},
    )


def save_row(connection, table, row):
    """Save one row and return "added", "unchanged", "conflict" or "rejected"."""
    existing = database.read_one(connection, f"SELECT * FROM {table} WHERE id = :id", {"id": row["id"]})

    # The record is already in the database: compare, but never overwrite
    if existing is not None:
        changed = []
        for column in row:
            if column not in ("created_by", "created_role") and existing[column] != row[column]:
                changed.append(column)
        if not changed:
            return "unchanged"
        report_issue(connection, "conflict", table, row["id"],
                     "New file has different values for: " + ", ".join(changed)
                     + ". The original was kept.")
        return "conflict"

    # The record is new: insert it
    try:
        database.insert_row(connection, table, row)
    except IntegrityError as error:
        # A mandatory column is empty, or the linked patient/encounter is unknown
        report_issue(connection, "rejected", table, row["id"], str(error.orig))
        return "rejected"
    return "added"


def check_value(connection, row):
    """Report a measurement that is outside the plausible range."""
    if row["code"] not in PLAUSIBLE_RANGES or row["value_number"] is None:
        return
    lowest, highest = PLAUSIBLE_RANGES[row["code"]]
    if not lowest <= row["value_number"] <= highest:
        report_issue(connection, "implausible_value", "observations", row["id"],
                     f"{row['code_label']} = {row['value_number']:.2f} {row['unit']} "
                     f"(expected {lowest} to {highest})")


def load_file(connection, file_path, user_id, counts):
    """Send one patient file through the three steps."""
    resources = read_bundle(file_path)

    # The order matters: a patient must exist before their encounters,
    # and an encounter before its conditions and observations.
    for patient in resources["Patient"]:
        result = save_row(connection, "patients", make_patient_row(patient, user_id))
        counts[result] += 1

    for encounter in resources["Encounter"]:
        result = save_row(connection, "encounters", make_encounter_row(encounter))
        counts[result] += 1

    for condition in resources["Condition"]:
        result = save_row(connection, "conditions", make_condition_row(condition))
        counts[result] += 1

    for observation in resources["Observation"]:
        for row in make_observation_rows(observation):
            result = save_row(connection, "observations", row)
            counts[result] += 1
            if result == "added":
                check_value(connection, row)


def run_ingestion(connection, folder_name, user_id):
    """Load every JSON file of data/<folder_name> and return a summary."""
    counts = {"added": 0, "unchanged": 0, "conflict": 0, "rejected": 0}
    files_read = 0

    for file_path in sorted((DATA_FOLDER / folder_name).rglob("*.json")):
        try:
            load_file(connection, file_path, user_id, counts)
            connection.commit()      # the whole file is saved...
            files_read += 1
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
            connection.rollback()    # ...or nothing from this file is saved
            report_issue(connection, "unreadable_file", "files", file_path.name, repr(error))

    database.insert_row(connection, "ingestion_runs", {
        "run_by": user_id,
        "folder": folder_name,
        "files_read": files_read,
        "rows_added": counts["added"],
        "rows_unchanged": counts["unchanged"],
        "rows_conflict": counts["conflict"],
        "rows_rejected": counts["rejected"],
    })
    connection.commit()
    return {"folder": folder_name, "files_read": files_read, **counts}


# This part runs only when the file is started directly, not when it is imported
if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 else "sample"
    database.create_tables()
    main_connection = database.open_connection()
    print(run_ingestion(main_connection, folder, "command_line"))
    main_connection.close()
