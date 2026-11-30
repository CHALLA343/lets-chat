from __future__ import annotations

import os
import secrets
import uuid
def generate_username():
    return random.choice(adjectives) + random.choice(animals)
from datetime import datetime, timedelta, timezone
from typing import Optional

from flask import Flask, jsonify, redirect, render_template, request
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_socketio import SocketIO, emit, join_room, leave_room
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash


def utcnow() -> datetime:
  return datetime.now(timezone.utc)


app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_urlsafe(32)

database_url = os.environ.get("DATABASE_URL", "").strip()
if database_url.startswith("postgres://"):
  database_url = database_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = database_url or "sqlite:///app.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager(app)

# Use gevent in production (Render), threading locally if gevent isn't available.
socketio = SocketIO(app, cors_allowed_origins="*", async_mode=os.environ.get("SOCKETIO_ASYNC_MODE", "threading"))


class User(UserMixin, db.Model):
  id = db.Column(db.Integer, primary_key=True)
  email = db.Column(db.String(255), unique=True, nullable=False, index=True)
  password_hash = db.Column(db.String(255), nullable=False)
  display_name = db.Column(db.String(80), nullable=False)
  gender = db.Column(db.String(10), nullable=True)  # "boy" or "girl"
  reset_token = db.Column(db.String(64), nullable=True)
  reset_token_expires = db.Column(db.DateTime(timezone=True), nullable=True)
  created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

  def get_id(self) -> str:
    return str(self.id)


class Room(db.Model):
  id = db.Column(db.String(36), primary_key=True)  # uuid
  created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
  is_active = db.Column(db.Boolean, nullable=False, default=True)


class RoomMember(db.Model):
  id = db.Column(db.Integer, primary_key=True)
  room_id = db.Column(db.String(36), db.ForeignKey("room.id"), nullable=False, index=True)
  user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
  joined_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)


class Message(db.Model):
  id = db.Column(db.Integer, primary_key=True)
  room_id = db.Column(db.String(36), db.ForeignKey("room.id"), nullable=False, index=True)
  user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
  text = db.Column(db.Text, nullable=False)
  message_type = db.Column(db.String(10), nullable=False, default="text")  # "text" or "voice"
  duration = db.Column(db.Float, nullable=True)  # voice message duration in seconds
  created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
  deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)


with app.app_context():
  db.create_all()


@login_manager.user_loader
def load_user(user_id: str) -> Optional[User]:
  return db.session.get(User, int(user_id))


# Force fresh page on every visit — no caching
@app.after_request
def add_no_cache(response):
  response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
  response.headers["Pragma"] = "no-cache"
  response.headers["Expires"] = "0"
  return response


@app.get("/")
def index():
  # Force logout so every visit starts with a fresh auth screen
  if current_user.is_authenticated:
    logout_user()
  return render_template("index.html")


@app.post("/api/auth/register")
def register():
  data = request.get_json(silent=True) or {}
  email = (data.get("email") or "").strip().lower()
  password = data.get("password") or ""
  display_name = generate_username()
  gender = (data.get("gender") or "").strip().lower()

  if len(password) < 8:
    return jsonify({"ok": False, "message": "Password must be at least 8 characters."}), 400
  if not display_name or len(display_name) < 2:
    return jsonify({"ok": False, "message": "Display name must be at least 2 characters."}), 400
  if gender not in ("boy", "girl"):
    return jsonify({"ok": False, "message": "Please select your gender."}), 400

  exists = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
  if exists:
    return jsonify({"ok": False, "message": "Email already registered. Please log in."}), 409

  user = User(
    email=email,
    password_hash=generate_password_hash(password),
    display_name=display_name,
    gender=gender,
  )
  db.session.add(user)
  db.session.commit()

  login_user(user)
  return jsonify({"ok": True, "user": {"email": user.email, "display_name": user.display_name, "gender": user.gender}})


@app.post("/api/auth/login")
def login():
  data = request.get_json(silent=True) or {}
  email = (data.get("email") or "").strip().lower()
  password = data.get("password") or ""

  user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
  if not user or not check_password_hash(user.password_hash, password):
    return jsonify({"ok": False, "message": "Invalid email or password."}), 401

  login_user(user)
  return jsonify({"ok": True, "user": {"email": user.email, "display_name": user.display_name, "gender": user.gender}})


@app.post("/api/auth/logout")
def logout():
  if current_user.is_authenticated:
    logout_user()
  return jsonify({"ok": True})


@app.post("/api/auth/forgot-password")
def forgot_password():
  data = request.get_json(silent=True) or {}
  email = (data.get("email") or "").strip().lower()

  if not email:
    return jsonify({"ok": False, "message": "Please enter your email."}), 400

  user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
  if not user:
    # Don't reveal whether the email exists
    return jsonify({"ok": True, "message": "If this email is registered, a reset token has been generated.", "token": None})

  token = secrets.token_urlsafe(32)
  user.reset_token = token
  user.reset_token_expires = utcnow() + timedelta(minutes=15)
  db.session.commit()

  # In a production app you'd send this via email; here we return it directly for demo purposes
  return jsonify({"ok": True, "message": "Reset token generated. Use it within 15 minutes.", "token": token})


@app.post("/api/auth/reset-password")
def reset_password():
  data = request.get_json(silent=True) or {}
  email = (data.get("email") or "").strip().lower()
  token = (data.get("token") or "").strip()
  new_password = data.get("new_password") or ""

  if not email or not token or len(new_password) < 8:
    return jsonify({"ok": False, "message": "All fields are required. Password must be 8+ characters."}), 400

  user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
  if not user or user.reset_token != token:
    return jsonify({"ok": False, "message": "Invalid reset token."}), 400

  if user.reset_token_expires and user.reset_token_expires < utcnow():
    return jsonify({"ok": False, "message": "Token has expired. Please request a new one."}), 400

  user.password_hash = generate_password_hash(new_password)
  user.reset_token = None
  user.reset_token_expires = None
  db.session.commit()

  return jsonify({"ok": True, "message": "Password has been reset. You can now log in."})


@app.get("/api/me")
def me():
  if not current_user.is_authenticated:
    return jsonify({"ok": True, "user": None})
  return jsonify(
    {
      "ok": True,
      "user": {
        "id": current_user.id,
        "email": current_user.email,
        "display_name": current_user.display_name,
        "gender": current_user.gender,
      },
    }
  )


# ---- Realtime random matching + messaging ----

sid_to_user_id: dict[str, int] = {}
user_id_to_sid: dict[int, str] = {}
queue: list[int] = []
active_room_by_user: dict[int, str] = {}


def serialize_message(msg: Message, user: User) -> dict:
  return {
    "id": msg.id,
    "room_id": msg.room_id,
    "user_id": msg.user_id,
    "display_name": user.display_name,
    "gender": user.gender,
    "text": "" if msg.deleted_at else msg.text,
    "message_type": msg.message_type or "text",
    "duration": msg.duration,
    "is_deleted": bool(msg.deleted_at),
    "created_at": msg.created_at.isoformat().replace("+00:00", "Z"),
  }


def broadcast_online_count():
  emit("online_count", {"count": len(user_id_to_sid)}, broadcast=True)


@socketio.on("connect")
def on_connect():
  emit("hello", {"ok": True})


@socketio.on("auth")
def on_auth(data):
  user_id = data.get("user_id")
  if not user_id:
    return

  user = db.session.get(User, int(user_id))
  if not user:
    return

  sid_to_user_id[request.sid] = user.id
  user_id_to_sid[user.id] = request.sid
  broadcast_online_count()


@socketio.on("find_match")
def on_find_match():
  user_id = sid_to_user_id.get(request.sid)
  if not user_id:
    emit("error_toast", {"message": "Please log in first."})
    return

  # Already in a room
  if user_id in active_room_by_user:
    emit("matched", {"room_id": active_room_by_user[user_id]})
    return

  # Already queued
  if user_id in queue:
    emit("queue_status", {"status": "queued"})
    return

  # Try to pair with someone else
  while queue:
    other_user_id = queue.pop(0)
    if other_user_id == user_id:
      continue
    if other_user_id in active_room_by_user:
      continue
    if other_user_id not in user_id_to_sid:
      continue

    room_id = str(uuid.uuid4())
    room = Room(id=room_id)
    db.session.add(room)
    db.session.add(RoomMember(room_id=room_id, user_id=user_id))
    db.session.add(RoomMember(room_id=room_id, user_id=other_user_id))
    db.session.commit()

    active_room_by_user[user_id] = room_id
    active_room_by_user[other_user_id] = room_id

    join_room(room_id)
    socketio.server.enter_room(user_id_to_sid[other_user_id], room_id)

    emit("matched", {"room_id": room_id})
    socketio.emit("matched", {"room_id": room_id}, to=user_id_to_sid[other_user_id])
    return

  queue.append(user_id)
  emit("queue_status", {"status": "queued"})


@socketio.on("leave_room")
def on_leave_room():
  user_id = sid_to_user_id.get(request.sid)
  if not user_id:
    return

  room_id = active_room_by_user.pop(user_id, None)
  if not room_id:
    # also remove from queue if queued
    if user_id in queue:
      queue.remove(user_id)
      emit("queue_status", {"status": "idle"})
    return

  leave_room(room_id)

  # Mark room inactive when someone leaves
  room = db.session.get(Room, room_id)
  if room:
    room.is_active = False
    db.session.commit()

  emit("room_left", {"room_id": room_id})
  emit("system_message", {"text": "You left the chat."})

  # Notify the other user if connected
  members = db.session.execute(db.select(RoomMember).where(RoomMember.room_id == room_id)).scalars().all()
  for m in members:
    if m.user_id != user_id and m.user_id in user_id_to_sid:
      active_room_by_user.pop(m.user_id, None)
      socketio.emit("peer_left", {"room_id": room_id}, to=user_id_to_sid[m.user_id])


@socketio.on("load_history")
def on_load_history(data):
  user_id = sid_to_user_id.get(request.sid)
  room_id = data.get("room_id")
  if not user_id or not room_id:
    return

  is_member = db.session.execute(
    db.select(RoomMember).where(RoomMember.room_id == room_id, RoomMember.user_id == user_id)
  ).scalar_one_or_none()
  if not is_member:
    return

  msgs = (
    db.session.execute(db.select(Message).where(Message.room_id == room_id).order_by(Message.created_at.asc()))
    .scalars()
    .all()
  )
  user_ids = {m.user_id for m in msgs}
  users = {u.id: u for u in db.session.execute(db.select(User).where(User.id.in_(user_ids))).scalars().all()}
  emit("chat_history", [serialize_message(m, users[m.user_id]) for m in msgs])


@socketio.on("send_message")
def on_send_message(data):
  user_id = sid_to_user_id.get(request.sid)
  room_id = data.get("room_id")
  text = (data.get("text") or "").strip()
  if text.startswith("/ai"):
    reply = simple_ai_reply(text)
    emit("new_message", {"text": reply}, to=room_id)
    return
  if not user_id or not room_id or not text:
    return

  is_member = db.session.execute(
    db.select(RoomMember).where(RoomMember.room_id == room_id, RoomMember.user_id == user_id)
  ).scalar_one_or_none()
  if not is_member:
    return

  msg = Message(room_id=room_id, user_id=user_id, text=text)
  db.session.add(msg)
  db.session.commit()

  user = db.session.get(User, user_id)
  payload = serialize_message(msg, user)
  emit("new_message", payload, to=room_id)


@socketio.on("delete_message")
def on_delete_message(data):
  user_id = sid_to_user_id.get(request.sid)
  message_id = data.get("message_id")
  if not user_id or not message_id:
    return

  msg = db.session.get(Message, int(message_id))
  if not msg or msg.user_id != user_id or msg.deleted_at:
    return

  msg.deleted_at = utcnow()
  db.session.commit()

  emit("message_deleted", {"message_id": msg.id}, to=msg.room_id)


@socketio.on("clear_chat")
def on_clear_chat(data):
  user_id = sid_to_user_id.get(request.sid)
  room_id = data.get("room_id")
  if not user_id or not room_id:
    return

  is_member = db.session.execute(
    db.select(RoomMember).where(RoomMember.room_id == room_id, RoomMember.user_id == user_id)
  ).scalar_one_or_none()
  if not is_member:
    return

  db.session.execute(db.delete(Message).where(Message.room_id == room_id))
  db.session.commit()
  emit("chat_cleared", {"room_id": room_id}, to=room_id)


@socketio.on("typing")
def on_typing(data):
  user_id = sid_to_user_id.get(request.sid)
  room_id = data.get("room_id")
  if not user_id or not room_id:
    return

  user = db.session.get(User, user_id)
  emit("typing", {"display_name": user.display_name}, to=room_id, include_self=False)


# ---- Voice Messages ----

@socketio.on("send_voice_message")
def on_send_voice_message(data):
  """Receive a base64-encoded audio blob and store it as a voice message."""
  user_id = sid_to_user_id.get(request.sid)
  room_id = data.get("room_id")
  audio_data = data.get("audio")  # base64 string
  duration = data.get("duration", 0)  # seconds
  if not user_id or not room_id or not audio_data:
    return

  is_member = db.session.execute(
    db.select(RoomMember).where(RoomMember.room_id == room_id, RoomMember.user_id == user_id)
  ).scalar_one_or_none()
  if not is_member:
    return

  # Cap duration label (audio data is whatever the client recorded)
  duration = min(float(duration), 120.0)

  msg = Message(
    room_id=room_id,
    user_id=user_id,
    text=audio_data,
    message_type="voice",
    duration=duration,
  )
  db.session.add(msg)
  db.session.commit()

  user = db.session.get(User, user_id)
  payload = serialize_message(msg, user)
  emit("new_message", payload, to=room_id)


@socketio.on("disconnect")
def on_disconnect():
  sid = request.sid
  user_id = sid_to_user_id.pop(sid, None)
  if user_id is not None:
    user_id_to_sid.pop(user_id, None)
    if user_id in queue:
      queue.remove(user_id)
    room_id = active_room_by_user.pop(user_id, None)
    if room_id:
      socketio.emit("peer_left", {"room_id": room_id}, to=room_id)
    broadcast_online_count()


if __name__ == "__main__":
  socketio.run(
    app,
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "5000")),
    debug=True,
    allow_unsafe_werkzeug=True,
  )
