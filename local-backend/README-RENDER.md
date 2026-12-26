# SENTRA Render pilot (testing only)
Deploy the separate pilot entry point, not main.py (private-LAN demo).

Render Dashboard → New Web Service → GitHub → Sentra-Winner.
- Branch: sentra-2/render-pilot
- Root directory: local-backend
- Runtime: Python 3
- Build: pip install -r requirements.txt
- Start: uvicorn render_pilot:app --host 0.0.0.0 --port $PORT --no-access-log
- Health check: /health
- Instance: Free, single instance

Initial deployment only exposes non-sensitive health and denies all protected endpoints until codes are configured. Set SENTRA_ENABLE_TEST_PUSH=false. No key upload is needed to check health.

After successful health check, create three distinct random secrets of at least 32 characters as Render environment variables SENTRA_ADMIN_CODE, SENTRA_STUDENT_1_CODE, SENTRA_STUDENT_2_CODE. Do not put them in Git, chat, URLs or screenshots. Credentials are individually bound to the first consenting device that registers during each server session. Before enabling FCM, verify the Android client does not send pairing keys as WebSocket URL query parameters to internet hosts, and turn off public WebSocket connection attempts. The cloud pilot does not support WebSocket delivery.

For real controlled drill push only: configure a Firebase service account with least privilege for FCM in project sentra-e9135 as a Render secret file, set GOOGLE_APPLICATION_CREDENTIALS to its absolute secret-file path, and verify the correct project; change SENTRA_ENABLE_TEST_PUSH to true only after consenting device enrollment. Deploys/restarts erase the in-memory registrations, so enrol again after enabling. Never commit the private key. Use drill-only messages, restore push disabled after the drill.

Render Free sleeps and can restart at any time. Database is deliberately in-memory and all records/registration bindings disappear after a restart. There is no durable delivery queue, background receipt verification, or deployment SLA. This is not for production or institutional emergency use. Persistent storage, reliable queue, true user authentication, monitoring, physical device tests and review remain required.

Offline tests: from local-backend run python -m unittest discover -s tests -p test_render_pilot.py -v (requires httpx in the test environment).
