"""Prepares data for the data analyst, who must not be able to recognise anyone.

Techniques used (the first two were seen in class):
    1. Pseudonymization: the patient id is replaced by a code.
    2. Bucketization: birth dates become age groups, and measurement dates become months.
    3. Suppression: names, city, text answers and real ids are never sent.
       A group of fewer than 5 similar people is hidden too (k-anonymity).
    4. Rounding: a very precise value works like a fingerprint.

Winsorization, swapping and noise were also seen in class. They are not used here, because
they change or hide unusual values, and the analyst needs those values to detect anomalies.
"""

import hashlib
import secrets
from datetime import date

from app.database import read_rows

MINIMUM_GROUP_SIZE = 5

# A random secret, created when the API starts and never saved anywhere.
# Without it, nobody can recalculate the code of a known patient.
SECRET = secrets.token_hex(32)


def make_patient_code(patient_id):
    """Same patient = same code, but the code does not reveal the id."""
    return hashlib.sha256((SECRET + patient_id).encode()).hexdigest()[:16]


def make_age_group(birth_date, death_date):
    """Turn a birth date into an age group (age at death for deceased patients)."""
    born = date.fromisoformat(birth_date)
    end = date.fromisoformat(death_date[:10]) if death_date else date.today()
    age = end.year - born.year
    if (end.month, end.day) < (born.month, born.day):
        age = age - 1    # the birthday has not happened yet this year

    if age < 18:
        return "0-17"
    if age < 40:
        return "18-39"
    if age < 65:
        return "40-64"
    return "65+"


def get_anonymous_patients(connection):
    """Return {real id: anonymous patient}, without the groups that are too small."""
    anonymous_patients = {}
    group_sizes = {}

    for row in read_rows(connection, "SELECT id, gender, birth_date, death_date FROM patients"):
        age_group = make_age_group(row["birth_date"], row["death_date"])
        anonymous_patients[row["id"]] = {
            "patient_code": make_patient_code(row["id"]),
            "gender": row["gender"],
            "age_group": age_group,
        }
        group = (row["gender"], age_group)
        group_sizes[group] = group_sizes.get(group, 0) + 1

    result = {}
    for patient_id, patient in anonymous_patients.items():
        if group_sizes[(patient["gender"], patient["age_group"])] >= MINIMUM_GROUP_SIZE:
            result[patient_id] = patient
    return result


def get_anonymous_observations(connection, code):
    """Return the numeric values of one LOINC code, without identities."""
    patients = get_anonymous_patients(connection)

    # Only numbers: text answers include HIV status or housing situation
    rows = read_rows(
        connection,
        "SELECT patient_id, code, code_label, date, value_number, unit FROM observations "
        "WHERE code = :code AND value_number IS NOT NULL", {"code": code},
    )

    result = []
    patient_codes = set()    # a set keeps each patient only once
    for row in rows:
        if row["patient_id"] in patients:
            patient = patients[row["patient_id"]]
            patient_codes.add(patient["patient_code"])
            result.append({
                **patient,
                "code": row["code"],
                "code_label": row["code_label"],
                "month": row["date"][:7],    # "2012-01-10T20:10" becomes "2012-01"
                "value": round(row["value_number"], 2),
                "unit": row["unit"],
            })

    if len(patient_codes) < MINIMUM_GROUP_SIZE:
        return []
    # Sorting by code hides the original order of the patients
    return sorted(result, key=lambda item: (item["patient_code"], item["month"]))
