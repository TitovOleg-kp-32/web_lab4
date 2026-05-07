from flask import Flask, redirect, request, jsonify, make_response
from flask_sock import Sock
import ssl
import secrets
import requests
from urllib.parse import urlencode
import os
import subprocess
import jwt
from jwt import algorithms
import threading
import time
import json
from websocket import WebSocketApp

import market_pb2

app = Flask(__name__)
app.secret_key = "lab4_secret_key_change_me"
sock = Sock(app)

CASDOOR_BASE_URL = "https://localhost:8443"
CLIENT_ID = "bc51d0983fe505ce310e"
CLIENT_SECRET = "5e61a2bfcc5b0da369c607e962d1db45a0bfdf59"
REDIRECT_URI = "https://127.0.0.1:5000/callback"
APPLICATION_NAME = "web_lab3"

BINANCE_SYMBOLS = ["btcusdt", "ethusdt", "bnbusdt"]

active_sessions = {}
sessions_lock = threading.Lock()


def get_mkcert_ca_bundle():
    try:
        caroot = subprocess.check_output(["mkcert", "-CAROOT"], text=True).strip()
        candidate = os.path.join(caroot, "rootCA.pem")
        if os.path.exists(candidate):
            return candidate
    except Exception:
        pass
    return True


VERIFY_CERT = get_mkcert_ca_bundle()


def get_jwks():
    jwks_url = f"{CASDOOR_BASE_URL}/.well-known/{APPLICATION_NAME}/jwks"
    resp = requests.get(jwks_url, timeout=15, verify=VERIFY_CERT)
    resp.raise_for_status()
    return resp.json()


def get_signing_key(token: str):
    unverified_header = jwt.get_unverified_header(token)
    kid = unverified_header.get("kid")
    if not kid:
        raise jwt.InvalidTokenError("JWT header does not contain 'kid'")

    jwks = get_jwks()
    keys = jwks.get("keys", [])

    for jwk in keys:
        if jwk.get("kid") == kid:
            return algorithms.RSAAlgorithm.from_jwk(jwk)

    raise jwt.InvalidTokenError("Matching JWK for token 'kid' was not found")


def validate_jwt_token(token: str):
    signing_key = get_signing_key(token)

    expected_issuer = "http://localhost:8443"

    payload = jwt.decode(
        token,
        key=signing_key,
        algorithms=["RS256"],
        audience=CLIENT_ID,
        issuer=expected_issuer,
        options={
            "require": ["exp", "iss", "aud"]
        },
        leeway=30
    )
    return payload


@app.get("/")
def index():
    return """
    <html>
      <head>
        <meta charset="utf-8">
        <title>Lab 4</title>
        <style>
          body {
            font-family: Arial, sans-serif;
            margin: 20px;
          }

          .page {
            display: flex;
            align-items: flex-start;
            gap: 40px;
          }

          .left-panel {
            min-width: 320px;
          }

          .right-panel {
            min-width: 520px;
          }

          h2, h3 {
            margin-top: 0;
          }

          .controls button {
            margin-right: 8px;
            margin-bottom: 10px;
            padding: 8px 14px;
            border: 1px solid #999;
            border-radius: 4px;
            cursor: pointer;
          }

          .btn-login {
            background: #f3f3f3;
          }

          .btn-connect {
            background: #dff5e1;
            border-color: #6dbb75;
          }

          .btn-subscribe {
            background: #e7eefc;
            border-color: #7c9be6;
          }

          .btn-disconnect {
            background: #f9dddd;
            border-color: #d87070;
          }

          .subscriptions label {
            display: inline-block;
            margin-right: 14px;
            margin-bottom: 10px;
          }

          .status-box {
            margin-bottom: 12px;
            padding: 8px 10px;
            border: 1px solid #ccc;
            width: fit-content;
          }

          .status-connected {
            color: #198754;
            font-weight: bold;
          }

          .status-disconnected {
            color: #c0392b;
            font-weight: bold;
          }

          .status-error {
            color: #d97706;
            font-weight: bold;
          }

          table {
            border-collapse: collapse;
            width: 100%;
          }

          th, td {
            border: 1px solid #bbb;
            padding: 8px 10px;
            text-align: left;
          }

          th {
            background: #f2f2f2;
          }

          .muted {
            color: #666;
            font-size: 14px;
          }
        </style>
      </head>
      <body>
        <h2>Lab 4</h2>

        <div class="page">
          <div class="left-panel">
            <div class="controls">
              <button class="btn-login" onclick="window.location.href='/login'">Login via Casdoor</button>
            </div>

            <h3>Subscriptions</h3>
            <div class="subscriptions">
              <label><input type="checkbox" value="BTCUSDT" checked> BTCUSDT</label>
              <label><input type="checkbox" value="ETHUSDT" checked> ETHUSDT</label>
              <label><input type="checkbox" value="BNBUSDT" checked> BNBUSDT</label>
            </div>

            <div class="controls">
              <button class="btn-connect" onclick="connectWs()">Connect WebSocket</button>
              <button class="btn-subscribe" onclick="subscribeWs()">Subscribe</button>
              <button class="btn-disconnect" onclick="disconnectWs()">Disconnect WebSocket</button>
            </div>

            <p class="muted">
              Спочатку потрібно пройти логін, щоб у браузері були cookie з токеном.
            </p>
          </div>

          <div class="right-panel">
            <h3>Live updates</h3>
            <div class="status-box">
              Status: <span id="ws-status" class="status-disconnected">Disconnected</span>
            </div>

            <table id="updates-table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Price</th>
                  <th>Event time</th>
                </tr>
              </thead>
              <tbody id="updates-body">
              </tbody>
            </table>
          </div>
        </div>

        <script src="https://cdn.jsdelivr.net/npm/protobufjs/dist/protobuf.min.js"></script>
        <script>
          let ws = null;
          let root = null;
          let SubscriptionRequest = null;
          let MarketUpdate = null;

          async function loadProto() {
            root = await protobuf.load("/proto/market.proto");
            SubscriptionRequest = root.lookupType("SubscriptionRequest");
            MarketUpdate = root.lookupType("MarketUpdate");
          }

          function selectedSymbols() {
            return Array.from(document.querySelectorAll('input[type=checkbox]:checked'))
              .map(x => x.value);
          }

          function setStatus(text, cls) {
            const statusEl = document.getElementById("ws-status");
            statusEl.textContent = text;
            statusEl.className = cls;
          }

          function formatEventTime(ms) {
            const d = new Date(ms);
            return d.toLocaleString();
          }

          function formatPrice(price) {
            const num = Number(price);
            if (Number.isNaN(num)) return price;
            return num.toFixed(2);
          }

          function upsertRow(obj) {
            const tbody = document.getElementById("updates-body");
            const rowId = "row-" + obj.symbol;
            let row = document.getElementById(rowId);

            if (!row) {
              row = document.createElement("tr");
              row.id = rowId;
              row.innerHTML = `
                <td class="symbol"></td>
                <td class="price"></td>
                <td class="event-time"></td>
              `;
              tbody.appendChild(row);
            }

            row.querySelector(".symbol").textContent = obj.symbol;
            row.querySelector(".price").textContent = formatPrice(obj.price);
            row.querySelector(".event-time").textContent = formatEventTime(obj.eventTime);
          }

          async function connectWs() {
            if (!root) {
              await loadProto();
            }

            if (ws && ws.readyState === WebSocket.OPEN) {
              setStatus("Already connected", "status-connected");
              return;
            }

            ws = new WebSocket("wss://127.0.0.1:5000/ws");
            ws.binaryType = "arraybuffer";

            ws.onopen = () => {
              setStatus("Connected", "status-connected");
            };

            ws.onmessage = (event) => {
              const bytes = new Uint8Array(event.data);
              const msg = MarketUpdate.decode(bytes);
              const obj = MarketUpdate.toObject(msg);
              upsertRow(obj);
            };

            ws.onclose = () => {
              setStatus("Disconnected", "status-disconnected");
            };

            ws.onerror = () => {
              setStatus("Error", "status-error");
            };
          }

          async function subscribeWs() {
            if (!ws || ws.readyState !== WebSocket.OPEN) {
              alert("WebSocket is not connected");
              return;
            }

            if (!root) {
              await loadProto();
            }

            const payload = { symbols: selectedSymbols() };
            const err = SubscriptionRequest.verify(payload);
            if (err) {
              alert(err);
              return;
            }

            const msg = SubscriptionRequest.create(payload);
            const buffer = SubscriptionRequest.encode(msg).finish();
            ws.send(buffer);
          }

          function disconnectWs() {
            if (ws) {
              ws.close();
              ws = null;
            } else {
              setStatus("Disconnected", "status-disconnected");
            }
          }

          loadProto();
        </script>
      </body>
    </html>
    """


@app.get("/proto/market.proto")
def serve_proto():
    with open("market.proto", "r", encoding="utf-8") as f:
        return app.response_class(f.read(), mimetype="text/plain")


@app.get("/login")
def login():
    state = secrets.token_urlsafe(16)

    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "scope": "openid profile email",
        "state": state,
    }

    auth_url = f"{CASDOOR_BASE_URL}/login/oauth/authorize?{urlencode(params)}"
    response = make_response(redirect(auth_url))
    response.set_cookie("oidc_state", state, httponly=True, samesite="Lax", secure=True)
    return response


@app.get("/callback")
def callback():
    code = request.args.get("code")
    state = request.args.get("state")
    saved_state = request.cookies.get("oidc_state")

    if not code or not state or state != saved_state:
        return jsonify({"error": "Invalid callback or state"}), 400

    token_url = f"{CASDOOR_BASE_URL}/api/login/oauth/access_token"

    data = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "code": code,
        "redirect_uri": REDIRECT_URI,
    }

    token_resp = requests.post(token_url, data=data, timeout=15, verify=VERIFY_CERT)

    if token_resp.status_code != 200:
        return jsonify({
            "error": "Failed to obtain token",
            "status_code": token_resp.status_code,
            "response": token_resp.text
        }), 400

    token_json = token_resp.json()
    access_token = token_json.get("access_token")
    id_token = token_json.get("id_token")

    if not access_token:
        return jsonify({"error": "Access token is missing in response"}), 400

    if not id_token:
        return jsonify({"error": "ID token is missing in response"}), 400

    response = make_response(redirect("/"))
    response.set_cookie("access_token", access_token, httponly=False, samesite="Lax", secure=True)
    response.set_cookie("id_token", id_token, httponly=False, samesite="Lax", secure=True)
    response.set_cookie("oidc_state", "", expires=0)
    return response


@app.get("/user-info")
def user_info():
    id_token = request.cookies.get("id_token")
    if not id_token:
        return jsonify({"error": "Unauthorized: token is missing"}), 401

    try:
        payload = validate_jwt_token(id_token)

        user_info_payload = {
            "sub": payload.get("sub"),
            "aud": payload.get("aud"),
            "iss": payload.get("iss"),
            "name": payload.get("name"),
            "email": payload.get("email"),
            "email_verified": payload.get("email_verified"),
            "preferred_username": payload.get("preferred_username"),
            "picture": payload.get("picture"),
            "exp": payload.get("exp"),
            "iat": payload.get("iat"),
        }

        return jsonify(user_info_payload)

    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Unauthorized: token is expired"}), 401
    except jwt.InvalidTokenError as e:
        return jsonify({"error": f"Unauthorized: invalid token ({str(e)})"}), 401
    except Exception as e:
        return jsonify({"error": f"Unauthorized: validation failed ({str(e)})"}), 401


@sock.route("/ws")
def websocket_endpoint(ws):
    cookie_header = request.headers.get("Cookie", "")
    cookies = {}

    for part in cookie_header.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            cookies[k] = v

    id_token = cookies.get("id_token")
    if not id_token:
        print("WebSocket auth failed: id_token is missing")
        ws.close()
        return

    try:
        claims = validate_jwt_token(id_token)
    except Exception as e:
        print(f"WebSocket auth failed: {e}")
        ws.close()
        return

    with sessions_lock:
        active_sessions[ws] = {
            "claims": claims,
            "symbols": set()
        }

    try:
        while True:
            data = ws.receive()
            if data is None:
                break

            if isinstance(data, str):
                continue

            req = market_pb2.SubscriptionRequest()
            req.ParseFromString(data)

            normalized = {
                s.upper() for s in req.symbols
                if s.upper() in {"BTCUSDT", "ETHUSDT", "BNBUSDT"}
            }

            with sessions_lock:
                if ws in active_sessions:
                    active_sessions[ws]["symbols"] = normalized

    except Exception as e:
        print(f"WebSocket session error: {e}")
    finally:
        with sessions_lock:
            active_sessions.pop(ws, None)

    




def broadcast_market_update(symbol: str, price: str, event_time: int):
    msg = market_pb2.MarketUpdate(
        symbol=symbol,
        price=price,
        event_time=event_time
    )
    payload = msg.SerializeToString()

    dead_sessions = []

    with sessions_lock:
        for ws, info in active_sessions.items():
            if symbol in info["symbols"]:
                try:
                    ws.send(payload)
                except Exception:
                    dead_sessions.append(ws)

        for ws in dead_sessions:
            active_sessions.pop(ws, None)


def on_binance_message(wsapp, message):
    try:
        data = json.loads(message)
        symbol = data.get("s")
        price = data.get("c")
        event_time = data.get("E")

        if symbol and price and event_time:
            broadcast_market_update(symbol, price, event_time)
    except Exception:
        pass


def on_binance_open(wsapp):
    params = [f"{symbol}@miniTicker" for symbol in BINANCE_SYMBOLS]
    sub_msg = {
        "method": "SUBSCRIBE",
        "params": params,
        "id": 1
    }
    wsapp.send(json.dumps(sub_msg))


def run_binance_listener():
    url = "wss://stream.binance.com:9443/ws"
    while True:
        try:
            wsapp = WebSocketApp(
                url,
                on_open=on_binance_open,
                on_message=on_binance_message
            )
            wsapp.run_forever()
        except Exception:
            time.sleep(5)


def start_background_threads():
    t = threading.Thread(target=run_binance_listener, daemon=True)
    t.start()


if __name__ == "__main__":
    start_background_threads()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain("localhost+2.pem", "localhost+2-key.pem")

    app.run(host="127.0.0.1", port=5000, debug=True, ssl_context=context, threaded=True)