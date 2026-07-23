"""
HustleFlex — Whoop -> Claude integration + Dashboard
-------------------------------------------------------
Working version: real Whoop OAuth, real data, real Claude suggestions,
plus a visual dashboard. Structured with user_id as a key throughout so
it's ready to extend to multiple clients later (currently in-memory only
-- swap TOKENS/dict for a real database before adding real clients).
"""

import os
import secrets
import requests
from flask import Flask, redirect, request, jsonify
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

WHOOP_CLIENT_ID = os.getenv("WHOOP_CLIENT_ID")
WHOOP_CLIENT_SECRET = os.getenv("WHOOP_CLIENT_SECRET")
REDIRECT_URI = os.getenv("REDIRECT_URI")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

WHOOP_AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
WHOOP_TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
WHOOP_API_BASE = "https://api.prod.whoop.com"

SCOPES = "offline read:recovery read:sleep read:workout read:profile"

TOKENS = {}
DEFAULT_USER = "me"


@app.route("/login")
def login():
    state = secrets.token_urlsafe(16)
    params = {
        "response_type": "code",
        "client_id": WHOOP_CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": state,
    }
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return redirect(f"{WHOOP_AUTH_URL}?{query}")


@app.route("/callback")
def callback():
    code = request.args.get("code")
    if not code:
        return "No authorization code returned.", 400

    resp = requests.post(
        WHOOP_TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": WHOOP_CLIENT_ID,
            "client_secret": WHOOP_CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
        },
    )
    if resp.status_code != 200:
        return f"Token exchange failed: {resp.status_code} {resp.text}", 400

    token_data = resp.json()
    TOKENS[DEFAULT_USER] = {
        "access_token": token_data["access_token"],
        "refresh_token": token_data.get("refresh_token"),
    }
    return redirect("/dashboard")


def _whoop_headers(user_id=DEFAULT_USER):
    return {"Authorization": f"Bearer {TOKENS[user_id]['access_token']}"}


def get_recent_sleep(user_id=DEFAULT_USER, limit=7):
    resp = requests.get(
        f"{WHOOP_API_BASE}/developer/v2/activity/sleep",
        headers=_whoop_headers(user_id),
        params={"limit": limit},
    )
    resp.raise_for_status()
    return resp.json()


def get_recent_workouts(user_id=DEFAULT_USER, limit=7):
    resp = requests.get(
        f"{WHOOP_API_BASE}/developer/v2/activity/workout",
        headers=_whoop_headers(user_id),
        params={"limit": limit},
    )
    resp.raise_for_status()
    return resp.json()


def get_recent_recovery(user_id=DEFAULT_USER, limit=7):
    resp = requests.get(
        f"{WHOOP_API_BASE}/developer/v2/recovery",
        headers=_whoop_headers(user_id),
        params={"limit": limit},
    )
    resp.raise_for_status()
    return resp.json()


def ask_claude_for_suggestion(sleep_data, workout_data):
    system_prompt = """You are a nutrition and training adjustment assistant
for HustleFlex, a coaching program for busy professional men. You will be
given a client's recent Whoop sleep and workout data. Suggest ONE small,
bounded adjustment for today only. Stay within these limits: calorie
adjustment max +/-200 kcal, protein never reduced, training intensity
adjustment max +/-20%. Keep the tone direct and human, like a coach texting
a client, 2-3 short sentences."""

    user_prompt = f"""Recent sleep data: {sleep_data}

Recent workout data: {workout_data}

Give today's adjustment."""

    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": "claude-sonnet-5",
            "max_tokens": 300,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        },
    )
    resp.raise_for_status()
    result = resp.json()
    return "\n".join(b["text"] for b in result["content"] if b["type"] == "text")


@app.route("/test-suggestion")
def test_suggestion():
    if DEFAULT_USER not in TOKENS:
        return redirect("/login")
    sleep_data = get_recent_sleep(limit=1)
    workout_data = get_recent_workouts(limit=3)
    suggestion = ask_claude_for_suggestion(sleep_data, workout_data)
    return jsonify({
        "claude_suggestion": suggestion,
        "sleep_data_used": sleep_data,
        "workout_data_used": workout_data,
    })


@app.route("/api/dashboard-data")
def api_dashboard_data():
    if DEFAULT_USER not in TOKENS:
        return jsonify({"error": "not_connected"}), 401

    sleep_data = get_recent_sleep(limit=7)
    workout_data = get_recent_workouts(limit=7)
    recovery_data = get_recent_recovery(limit=7)

    sleep_points = []
    for r in reversed(sleep_data.get("records", [])):
        sleep_points.append({
            "date": r["start"][:10],
            "performance": r["score"]["sleep_performance_percentage"],
            "efficiency": r["score"]["sleep_efficiency_percentage"],
        })

    recovery_points = []
    for r in reversed(recovery_data.get("records", [])):
        score = r.get("score") or {}
        recovery_points.append({
            "date": r.get("updated_at", "")[:10],
            "recovery_score": score.get("recovery_score"),
            "hrv": score.get("hrv_rmssd_milli"),
            "rhr": score.get("resting_heart_rate"),
        })

    workout_points = []
    for r in reversed(workout_data.get("records", [])):
        workout_points.append({
            "date": r["start"][:10],
            "sport": r.get("sport_name", "workout"),
            "strain": r["score"]["strain"],
            "avg_hr": r["score"]["average_heart_rate"],
        })

    suggestion = None
    try:
        suggestion = ask_claude_for_suggestion(sleep_data, workout_data)
    except Exception as e:
        suggestion = f"(Could not generate suggestion: {e})"

    return jsonify({
        "sleep": sleep_points,
        "recovery": recovery_points,
        "workouts": workout_points,
        "suggestion": suggestion,
    })


@app.route("/dashboard")
def dashboard():
    if DEFAULT_USER not in TOKENS:
        return redirect("/login")

    return """
<!DOCTYPE html>
<html>
<head>
<title>HustleFlex Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<style>
  body { font-family: -apple-system, sans-serif; background: #0B0B0C; color: #F5F2EC; margin: 0; padding: 32px; }
  h1 { color: #B5502A; }
  .card { background: #161516; border: 1px solid #3A3A3D; border-left: 3px solid #B5502A;
          border-radius: 8px; padding: 20px; margin-bottom: 24px; }
  .suggestion { font-size: 18px; line-height: 1.5; }
  canvas { max-height: 300px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
</style>
</head>
<body>
  <h1>HustleFlex Dashboard</h1>
  <div class="card">
    <h3>Today's Suggestion</h3>
    <div class="suggestion" id="suggestion">Loading...</div>
  </div>
  <div class="grid">
    <div class="card"><h3>Sleep Performance %</h3><canvas id="sleepChart"></canvas></div>
    <div class="card"><h3>Recovery Score</h3><canvas id="recoveryChart"></canvas></div>
    <div class="card"><h3>Workout Strain</h3><canvas id="strainChart"></canvas></div>
    <div class="card"><h3>Resting Heart Rate</h3><canvas id="rhrChart"></canvas></div>
  </div>

<script>
fetch('/api/dashboard-data').then(r => r.json()).then(data => {
  if (data.error) {
    document.getElementById('suggestion').innerText = 'Not connected — visit /login first.';
    return;
  }
  document.getElementById('suggestion').innerText = data.suggestion;

  const chartOpts = {
    scales: { x: { ticks: { color: '#C9C2B5' } }, y: { ticks: { color: '#C9C2B5' } } },
    plugins: { legend: { labels: { color: '#F5F2EC' } } }
  };

  new Chart(document.getElementById('sleepChart'), {
    type: 'line',
    data: { labels: data.sleep.map(d => d.date),
      datasets: [{ label: 'Sleep Performance %', data: data.sleep.map(d => d.performance),
        borderColor: '#B5502A', backgroundColor: 'rgba(181,80,42,0.2)' }] },
    options: chartOpts
  });

  new Chart(document.getElementById('recoveryChart'), {
    type: 'line',
    data: { labels: data.recovery.map(d => d.date),
      datasets: [{ label: 'Recovery Score', data: data.recovery.map(d => d.recovery_score),
        borderColor: '#3A3A3D', backgroundColor: 'rgba(58,58,61,0.4)' }] },
    options: chartOpts
  });

  new Chart(document.getElementById('strainChart'), {
    type: 'bar',
    data: { labels: data.workouts.map(d => d.date + ' ' + d.sport),
      datasets: [{ label: 'Strain', data: data.workouts.map(d => d.strain),
        backgroundColor: '#B5502A' }] },
    options: chartOpts
  });

  new Chart(document.getElementById('rhrChart'), {
    type: 'line',
    data: { labels: data.recovery.map(d => d.date),
      datasets: [{ label: 'Resting HR', data: data.recovery.map(d => d.rhr),
        borderColor: '#C9C2B5', backgroundColor: 'rgba(201,194,181,0.2)' }] },
    options: chartOpts
  });
});
</script>
</body>
</html>
"""


@app.route("/webhook", methods=["POST"])
def webhook():
    print("Webhook received:", request.json)
    return "", 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port, debug=False)