"""Shows the access rules from the outside, with the requests package used in class.

Start the API first (uvicorn app.main:app), then in a second terminal:  python demo.py
"""

import requests

API = "http://127.0.0.1:8000"


def call(title, method, path, role, user_id, body=None):
    """Send one request, print the status code and return the answer."""
    headers = {"X-Role": role, "X-User-Id": user_id}
    response = requests.request(method, API + path, headers=headers, json=body, timeout=10)
    print(response.status_code, "-", title)
    if response.status_code >= 400:
        print("      ", response.json()["detail"])
    return response.json()


patients = call("a clinician lists the patients", "GET", "/patients", "clinician", "dr_martin")
first_id = patients[0]["id"]
second_id = patients[1]["id"]

call("a patient reads their own record", "GET", f"/patients/{first_id}", "patient", first_id)
call("a patient tries to read someone else's record", "GET", f"/patients/{second_id}", "patient", first_id)
call("a data manager tries to add a comment", "POST", f"/patients/{first_id}/comments",
     "data_manager", "kenza", {"text": "Hello"})
call("a clinician tries to delete a patient", "DELETE", f"/patients/{first_id}", "clinician", "dr_martin")

anonymous = call("an analyst lists the anonymized patients", "GET", "/anonymized/patients", "data_analyst", "analyst1")
print("       First one:", anonymous[0])
