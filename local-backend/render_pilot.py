"""Restricted internet-hosted SENTRA drill pilot; not for live emergencies."""
import hmac
import os
import secrets
import time
import json
from typing import Annotated
from fastapi import FastAPI, Header, HTTPException, Depends, Query, Request
from pydantic import BaseModel, Field
from database import DeviceLimitExceededError, SentraLocalDatabase, CLOUD_PILOT_MAX_TEST_DEVICES
from firebase_service import LocalFirebaseService

PREFIX = "[SENTRA TEST] "
PROJECT = "sentra-e9135"
PILOT_SLOTS = ("ADMIN",) + tuple(f"STUDENT_{i}" for i in range(1, 10))

class Register(BaseModel):
    deviceId: str = Field(min_length=3, max_length=120)
    userName: str = Field(default="", max_length=100)
    campusZone: str = Field(default="IIST Block A", max_length=100)
    fcmToken: str = Field(default="", max_length=4096)

class Alert(BaseModel):
    incidentId: str = Field(default="", max_length=64)
    emergencyType: str = Field(default="OTHER", max_length=40)
    severity: str = Field(default="HIGH", max_length=20)
    targetZones: list[str] = Field(default_factory=lambda: ["IIST Block A"], max_length=10)
    instructions: str = Field(min_length=1, max_length=1000)

class Ack(BaseModel):
    incidentId: str = Field(min_length=3, max_length=64)
    deviceId: str = Field(min_length=3, max_length=120)

class Resolve(BaseModel):
    incidentId: str = Field(min_length=3, max_length=64)

def create_app(db=None, fcm=None, codes=None, push_enabled=None):
    # Ephemeral by design on Render Free. All test accounts must re-enrol after restart.
    db = db or SentraLocalDatabase(":memory:", max_test_devices=CLOUD_PILOT_MAX_TEST_DEVICES, cloud_pilot=True)
    if codes is None:
        codes = {slot: os.environ.get("SENTRA_" + slot + "_CODE", "") for slot in PILOT_SLOTS}
    valid = {slot: code for slot, code in codes.items() if slot in PILOT_SLOTS and isinstance(code, str) and 32 <= len(code) <= 256}
    if len(set(valid.values())) != len(valid):
        raise RuntimeError("Pilot credentials must be distinct.")
    if push_enabled is None:
        push_enabled = os.environ.get("SENTRA_ENABLE_TEST_PUSH", "false").lower() == "true"
    if fcm is None:
        fcm = None
        if push_enabled:
            path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
            try:
                with open(path, encoding="utf-8") as file:
                    if json.load(file).get("project_id") != PROJECT:
                        raise ValueError("Project mismatch")
                fcm = LocalFirebaseService(project_id=PROJECT)
            except (OSError, ValueError, TypeError):
                pass
    bound = {}
    last_alert = 0.0
    app = FastAPI(title="SENTRA controlled drill pilot", docs_url=None, redoc_url=None, openapi_url=None)

    def authenticate(code: Annotated[str | None, Header(alias="X-Sentra-Pairing-Code")] = None):
        if code and len(code) <= 256:
            for slot, secret in valid.items():
                if hmac.compare_digest(code.encode(), secret.encode()):
                    return slot
        raise HTTPException(401, "Valid individual pilot pairing code required.")

    def admin(slot: str = Depends(authenticate)):
        if slot != "ADMIN":
            raise HTTPException(403, "Administrator required.")
        return slot

    def enrolled(slot: str):
        if slot not in bound:
            raise HTTPException(409, "Register this test phone first.")
        return bound[slot]

    def ready():
        return bool(push_enabled and fcm is not None and fcm.is_ready)

    def public_alert(alert, slot):
        result = dict(alert)
        if slot != "ADMIN":
            result.pop("acknowledgements", None)
        return result

    def matching(alert, device):
        zones = {z.strip().lower() for z in alert["targetZones"]}
        return "entire campus" in zones or device["campusZone"].strip().lower() in zones

    def targets(zones):
        return db.get_approved_student_devices(zones) if ready() else []

    def dispatch(alert, event_type):
        selected = targets(alert["targetZones"])
        accepted = failed = 0
        if selected:
            results = fcm.send_to_devices(
                devices=selected, incident_id=alert["incidentId"], event_type=event_type,
                emergency_type=alert["emergencyType"], severity=alert["severity"],
                target_zones=alert["targetZones"],
                instructions=alert["instructions"] if event_type == "EMERGENCY" else PREFIX + "Drill complete. ALL CLEAR.",
                created_at_ms=int(time.time() * 1000), created_by="Campus Admin (DRILL)",
            )
            for result in results:
                accepted += int(result.accepted)
                failed += int(not result.accepted)
                db.record_delivery_attempt(alert["incidentId"], result.device_id, "FCM", "FCM_ACCEPTED" if result.accepted else "FAILED")
                if result.unregistered:
                    db.mark_fcm_token_invalid(result.device_id)
        return accepted, failed, len(selected)

    @app.get("/health")
    async def health():
        total, students = db.count_registered_devices()
        return {"status":"OK", "mode":"LOCAL_PROTOTYPE", "cloudPilot":True,
                "testOnly":True, "storage":"EPHEMERAL", "firebaseReady":ready(),
                "firebaseProjectId":PROJECT, "firebaseStatus":"Test push enabled" if ready() else "Test push disabled",
                "registeredDevices":total, "registeredStudents":students, "maxTestDevices":db.max_test_devices, "activeWsConnections":0}

    @app.post("/devices/register")
    async def register(req: Register, slot: str = Depends(authenticate)):
        device_id = req.deviceId.strip()
        if len(device_id) < 3:
            raise HTTPException(400, "Invalid device ID.")
        if slot in bound and bound[slot] != device_id:
            raise HTTPException(409, "Credential already bound to a different phone.")
        if any(other != slot and value == device_id for other, value in bound.items()):
            raise HTTPException(409, "Device belongs to another credential.")
        if slot != "ADMIN" and req.fcmToken and any(d["deviceId"] != device_id and d.get("fcmToken") == req.fcmToken for d in db.list_devices(include_tokens=True)):
            raise HTTPException(409, "Token already enrolled.")
        role = "ADMIN" if slot == "ADMIN" else "STUDENT"
        try:
            db.register_device(device_id, slot, role, req.campusZone, req.fcmToken if role == "STUDENT" else "")
        except DeviceLimitExceededError as exc:
            raise HTTPException(409, str(exc)) from exc
        bound[slot] = device_id
        total, students = db.count_registered_devices()
        return {"status":"OK","role":role,"approved":True,"deviceId":device_id,"message":"Test device registered", "registeredDevices":total,"registeredStudents":students,"maxTestDevices":db.max_test_devices}

    @app.get("/devices")
    async def devices(slot: str = Depends(admin)):
        enrolled(slot)
        total, students = db.count_registered_devices()
        return {"devices":db.list_devices(),"registeredDevices":total,"registeredStudents":students,"maxTestDevices":db.max_test_devices}

    @app.post("/alerts/create")
    async def create(req: Alert, slot: str = Depends(admin)):
        nonlocal last_alert
        enrolled(slot)
        incident = req.incidentId.strip().upper() or "SNT" + secrets.token_hex(5).upper()
        existing = db.get_alert(incident)
        if existing:
            return {"accepted":True,"duplicate":True,"incidentId":incident,
                    "deliveryChannel":existing["dispatchChannel"],
                    "targetedStudentsCount":existing["fcmAcceptedCount"]+existing["fcmFailedCount"],
                    "fcmAcceptedCount":existing["fcmAcceptedCount"],"fcmFailedCount":existing["fcmFailedCount"],
                    "wsDeliveredCount":existing["wsDeliveredCount"],"firebaseReady":ready(),
                    "message":"Existing test incident; no resend","alert":existing}
        if time.monotonic() - last_alert < 60 and last_alert:
            raise HTTPException(429, "Allow 60 seconds between test drills.")
        zones = [z.strip()[:100] for z in req.targetZones if z.strip()]
        if not zones or not req.instructions.strip():
            raise HTTPException(400, "Zone and instructions required.")
        last_alert = time.monotonic()
        text = req.instructions.strip()
        if not text.startswith(PREFIX):
            text = PREFIX + text
        alert, _ = db.create_alert(incident, req.emergencyType, req.severity, zones, text, "Campus Admin (DRILL)", int(time.time()*1000), "TEST_SAVED")
        accepted, failed, count = dispatch(alert, "EMERGENCY")
        channel = "FCM_PUSH" if count else "TEST_SAVED_NO_PUSH"
        if not ready():
            message = "Test saved; Firebase push unavailable. No notification sent."
        elif not count:
            message = "Test saved; no matching registered students. No notification sent."
        elif not accepted:
            message = "Test saved; Firebase accepted no notifications."
        else:
            message = "Test saved; FCM acceptance is not device delivery."
        db.update_alert_dispatch_stats(incident, channel, accepted, failed, 0)
        return {"accepted":True,"duplicate":False,"incidentId":incident,"deliveryChannel":channel,
                "targetedStudentsCount":count,"fcmAcceptedCount":accepted,"fcmFailedCount":failed,
                "wsDeliveredCount":0,"firebaseReady":ready(),"message":message,
                "alert":db.get_alert(incident)}

    @app.get("/alerts/active")
    @app.get("/alerts/history")
    async def history(request: Request, limit: int = Query(50,ge=1,le=200), slot: str = Depends(authenticate)):
        device = db.get_device(enrolled(slot))
        rows = db.list_alert_history(limit)
        if request.url.path.endswith("/active"):
            rows = [a for a in rows if a["status"] == "ACTIVE"]
        return {"registeredStudents":db.count_registered_devices()[1],"alerts":[public_alert(a,slot) for a in rows if slot == "ADMIN" or matching(a,device)]}

    @app.post("/alerts/acknowledge")
    async def ack(req: Ack, slot: str = Depends(authenticate)):
        if slot == "ADMIN" or enrolled(slot) != req.deviceId:
            raise HTTPException(403, "Only the enrolled student can acknowledge.")
        incident = req.incidentId.strip().upper()
        alert = db.get_alert(incident)
        device = db.get_device(req.deviceId)
        if not alert or not matching(alert,device):
            raise HTTPException(404, "Test alert not found.")
        summary = db.record_acknowledgement(incident, req.deviceId, slot, int(time.time()*1000))
        summary.pop("acknowledgements",None)
        return {"status":"OK","message":"Drill acknowledgement saved",**summary}

    @app.post("/alerts/resolve")
    async def resolve(req: Resolve, slot: str = Depends(admin)):
        enrolled(slot)
        incident = req.incidentId.strip().upper()
        alert = db.get_alert(incident)
        if not alert:
            raise HTTPException(404, "Test alert not found.")
        if alert["status"] == "RESOLVED":
            return {"status":"OK","incidentId":incident,"message":"Already resolved; no resend"}
        alert = db.resolve_alert(incident,"Campus Admin (DRILL)",int(time.time()*1000))
        accepted, failed, count = dispatch(alert,"ALL_CLEAR")
        return {"status":"OK","incidentId":incident,"fcmAcceptedCount":accepted,"wsDeliveredCount":0,
                "message":"Drill resolved; push acceptance is not receipt." if count else "Drill resolved; no push sent.","alert":alert}

    return app

app = create_app()
