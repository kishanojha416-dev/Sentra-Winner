"""Offline tests for Render pilot. No network or real Firebase calls."""
import unittest
from fastapi.testclient import TestClient
from render_pilot import create_app

CODES = {"ADMIN":"a"*40,"STUDENT_1":"b"*40,"STUDENT_2":"c"*40}
def headers(slot):
    return {"X-Sentra-Pairing-Code":CODES[slot]}

class RenderPilotTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(codes=CODES,push_enabled=False))
    def register(self,slot,device):
        return self.client.post("/devices/register",headers=headers(slot),json={"deviceId":device,"campusZone":"IIST Block A"})
    def test_public_health_no_auth_and_push_disabled(self):
        self.assertEqual(self.client.get("/health").status_code,200)
        self.assertFalse(self.client.get("/health").json()["firebaseReady"])
        self.assertEqual(self.client.get("/alerts/history").status_code,401)
    def test_roles_and_bound_devices(self):
        self.assertEqual(self.register("ADMIN","admin-phone").status_code,200)
        self.assertEqual(self.register("STUDENT_1","student-phone").status_code,200)
        self.assertEqual(self.register("STUDENT_1","other-phone").status_code,409)
        self.assertEqual(self.register("STUDENT_2","student-phone").status_code,409)
        self.assertEqual(self.client.post("/alerts/create",headers=headers("STUDENT_1"),json={"instructions":"drill"}).status_code,403)
    def test_drill_create_ack_resolve_and_duplicate(self):
        self.register("ADMIN","admin-phone")
        self.register("STUDENT_1","student-phone")
        self.register("STUDENT_2","student-two")
        payload={"incidentId":"SNT123","instructions":"Drill only","targetZones":["IIST Block A"]}
        first=self.client.post("/alerts/create",headers=headers("ADMIN"),json=payload).json()
        self.assertEqual(first["deliveryChannel"],"TEST_SAVED_NO_PUSH")
        self.assertTrue(first["alert"]["instructions"].startswith("[SENTRA TEST]"))
        self.assertTrue(self.client.post("/alerts/create",headers=headers("ADMIN"),json=payload).json()["duplicate"])
        ack={"incidentId":"SNT123","deviceId":"student-two"}
        self.assertEqual(self.client.post("/alerts/acknowledge",headers=headers("STUDENT_1"),json=ack).status_code,403)
        ack["deviceId"]="student-phone"
        result=self.client.post("/alerts/acknowledge",headers=headers("STUDENT_1"),json=ack)
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["acknowledgedSafe"],1)
        self.assertNotIn("acknowledgements",self.client.get("/alerts/history",headers=headers("STUDENT_2")).json()["alerts"][0])
        self.assertEqual(self.client.post("/alerts/resolve",headers=headers("ADMIN"),json={"incidentId":"SNT123"}).status_code,200)
        self.assertEqual(self.client.get("/alerts/active",headers=headers("ADMIN")).json()["alerts"],[])
    def test_enabled_push_targets_only_enrolled_matching_students(self):
        from types import SimpleNamespace
        class FakeFcm:
            is_ready = True
            def __init__(self):
                self.calls = []
            def send_to_devices(self, **kwargs):
                self.calls.append(kwargs)
                return [SimpleNamespace(device_id=d["deviceId"], accepted=True, unregistered=False) for d in kwargs["devices"]]
        fake = FakeFcm()
        client = TestClient(create_app(codes=CODES,push_enabled=True,fcm=fake))
        for slot, device, zone in (("ADMIN","admin-phone","Block A"),("STUDENT_1","student-one","Block A"),("STUDENT_2","student-two","Block B")):
            self.assertEqual(client.post("/devices/register",headers=headers(slot),json={"deviceId":device,"campusZone":zone,"fcmToken":"token-"+device}).status_code,200)
        result=client.post("/alerts/create",headers=headers("ADMIN"),json={"instructions":"Drill","targetZones":["Block A"]}).json()
        self.assertEqual(result["fcmAcceptedCount"],1)
        self.assertEqual([d["deviceId"] for d in fake.calls[0]["devices"]],["student-one"])
        self.assertTrue(fake.calls[0]["instructions"].startswith("[SENTRA TEST]"))
        payload={"incidentId":result["incidentId"],"instructions":"Drill","targetZones":["Block A"]}
        repeat=client.post("/alerts/create",headers=headers("ADMIN"),json=payload).json()
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(repeat["targetedStudentsCount"],1)
        self.assertEqual(repeat["fcmAcceptedCount"],1)
        self.assertEqual(len(fake.calls),1)

    def test_no_matching_students_is_explicit(self):
        class FakeFcm:
            is_ready = True
            def send_to_devices(self, **kwargs):
                raise AssertionError("No device should be targeted")
        client=TestClient(create_app(codes=CODES,push_enabled=True,fcm=FakeFcm()))
        for slot, device, zone in (("ADMIN","admin-phone","Block A"),("STUDENT_1","student-one","Block B")):
            self.assertEqual(client.post("/devices/register",headers=headers(slot),json={"deviceId":device,"campusZone":zone}).status_code,200)
        result=client.post("/alerts/create",headers=headers("ADMIN"),json={"instructions":"Drill","targetZones":["Block A"]}).json()
        self.assertEqual(result["targetedStudentsCount"],0)
        self.assertEqual(result["deliveryChannel"],"TEST_SAVED_NO_PUSH")
        self.assertIn("no matching registered students",result["message"])

    def test_invalid_or_missing_credentials_fail_closed(self):
        client=TestClient(create_app(codes={"ADMIN":"weak"},push_enabled=False))
        self.assertEqual(client.get("/alerts/history",headers={"X-Sentra-Pairing-Code":"weak"}).status_code,401)

if __name__ == "__main__":
    unittest.main()
