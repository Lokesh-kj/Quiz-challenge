
import os
import io
import json
import sqlite3
import secrets
from datetime import datetime
from functools import wraps

import qrcode
from flask import (
    Flask, render_template, request, jsonify,
    session, redirect, url_for, send_file, abort
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-key-for-production")
DATABASE = "lns_quiz.db"

ORGANIZER_EMAIL = os.environ.get("ORGANIZER_EMAIL", "organizer@lns.com")
ORGANIZER_PASSWORD = os.environ.get("ORGANIZER_PASSWORD", "LNSadmin123!")


def db():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database():
    con = db()
    con.executescript("""
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            usn TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quizzes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            join_code TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quiz_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT NOT NULL,
            correct TEXT NOT NULL,
            FOREIGN KEY (quiz_id) REFERENCES quizzes(id)
        );

        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            quiz_id INTEGER NOT NULL,
            score INTEGER DEFAULT 0,
            correct_count INTEGER DEFAULT 0,
            wrong_count INTEGER DEFAULT 0,
            current_index INTEGER DEFAULT 0,
            started_at REAL,
            completed INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (student_id) REFERENCES students(id),
            FOREIGN KEY (quiz_id) REFERENCES quizzes(id)
        );

        CREATE TABLE IF NOT EXISTS answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            selected TEXT,
            is_correct INTEGER DEFAULT 0,
            UNIQUE(attempt_id, question_id),
            FOREIGN KEY (attempt_id) REFERENCES attempts(id),
            FOREIGN KEY (question_id) REFERENCES questions(id)
        );
    """)
    con.commit()
    con.close()


initialize_database()


def student_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get("role") != "student":
            return jsonify({"error": "Please log in as a student."}), 401
        return fn(*args, **kwargs)
    return wrapper


def organizer_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if session.get("role") != "organizer":
            return jsonify({"error": "Organizer login required."}), 401
        return fn(*args, **kwargs)
    return wrapper


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    role = data.get("role")

    if role == "organizer":
        email = data.get("email", "").strip().lower()
        password = data.get("password", "")
        if email == ORGANIZER_EMAIL.lower() and password == ORGANIZER_PASSWORD:
            session.clear()
            session["role"] = "organizer"
            session["organizer_email"] = email
            return jsonify({"message": "Organizer login successful."})
        return jsonify({"error": "Incorrect organizer email or password."}), 401

    if role == "student":
        usn = data.get("usn", "").strip().upper()
        password = data.get("password", "")
        con = db()
        student = con.execute(
            "SELECT * FROM students WHERE usn = ?", (usn,)
        ).fetchone()
        con.close()

        if student and check_password_hash(student["password"], password):
            session.clear()
            session["role"] = "student"
            session["student_id"] = student["id"]
            session["student_name"] = student["name"]
            session["student_usn"] = student["usn"]
            return jsonify({"message": "Student login successful."})

        return jsonify({"error": "Invalid USN or password."}), 401

    return jsonify({"error": "Select a valid portal."}), 400


@app.route("/api/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    name = data.get("name", "").strip()
    usn = data.get("usn", "").strip().upper()
    password = data.get("password", "")

    if not name or not usn or len(password) < 6:
        return jsonify({"error": "Enter name, USN and a password of at least 6 characters."}), 400

    con = db()
    try:
        con.execute(
            "INSERT INTO students (name, usn, password) VALUES (?, ?, ?)",
            (name, usn, generate_password_hash(password))
        )
        con.commit()
    except sqlite3.IntegrityError:
        con.close()
        return jsonify({"error": "This USN is already registered."}), 409

    con.close()
    return jsonify({"message": "Registration successful. You can now log in."})


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "Logged out."})


@app.route("/api/me")
def me():
    return jsonify({
        "role": session.get("role"),
        "name": session.get("student_name"),
        "usn": session.get("student_usn")
    })


@app.route("/api/quizzes")
def quizzes():
    con = db()
    rows = con.execute("""
        SELECT q.id, q.title, q.description, q.join_code,
               COUNT(questions.id) AS question_count
        FROM quizzes q
        LEFT JOIN questions ON questions.quiz_id = q.id
        GROUP BY q.id
        ORDER BY q.id DESC
    """).fetchall()
    con.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/quizzes", methods=["POST"])
@organizer_required
def create_quiz():
    data = request.get_json(silent=True) or {}
    title = data.get("title", "").strip()
    description = data.get("description", "").strip()
    questions_data = data.get("questions", [])

    if not title or not questions_data:
        return jsonify({"error": "Enter a quiz title and at least one question."}), 400

    for q in questions_data:
        if not all(str(q.get(k, "")).strip() for k in
                   ["question", "a", "b", "c", "d", "correct"]):
            return jsonify({"error": "Complete every question and all four options."}), 400
        if q["correct"].upper() not in ["A", "B", "C", "D"]:
            return jsonify({"error": "Correct answer must be A, B, C or D."}), 400

    code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8].upper()

    con = db()
    cursor = con.execute(
        "INSERT INTO quizzes (title, description, join_code, created_at) VALUES (?, ?, ?, ?)",
        (title, description, code, datetime.now().isoformat(timespec="seconds"))
    )
    quiz_id = cursor.lastrowid

    for q in questions_data:
        con.execute("""
            INSERT INTO questions
            (quiz_id, question, option_a, option_b, option_c, option_d, correct)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            quiz_id, q["question"].strip(), q["a"].strip(),
            q["b"].strip(), q["c"].strip(), q["d"].strip(),
            q["correct"].upper()
        ))

    con.commit()
    con.close()
    return jsonify({"message": "Quiz created successfully.", "id": quiz_id, "code": code})


@app.route("/api/join/<int:quiz_id>", methods=["POST"])
@student_required
def join_quiz(quiz_id):
    con = db()
    quiz = con.execute("SELECT * FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
    count = con.execute(
        "SELECT COUNT(*) AS total FROM questions WHERE quiz_id = ?", (quiz_id,)
    ).fetchone()["total"]

    if not quiz or count == 0:
        con.close()
        return jsonify({"error": "Quiz not found or has no questions."}), 404

    cursor = con.execute("""
        INSERT INTO attempts (student_id, quiz_id, created_at)
        VALUES (?, ?, ?)
    """, (
        session["student_id"], quiz_id,
        datetime.now().isoformat(timespec="seconds")
    ))
    attempt_id = cursor.lastrowid
    con.commit()
    con.close()
    return jsonify({"attempt_id": attempt_id, "title": quiz["title"], "total": count})


def get_owned_attempt(con, attempt_id):
    return con.execute("""
        SELECT attempts.*, quizzes.title
        FROM attempts JOIN quizzes ON quizzes.id = attempts.quiz_id
        WHERE attempts.id = ? AND attempts.student_id = ?
    """, (attempt_id, session["student_id"])).fetchone()


@app.route("/api/attempt/<int:attempt_id>/question")
@student_required
def get_question(attempt_id):
    con = db()
    attempt = get_owned_attempt(con, attempt_id)

    if not attempt or attempt["completed"]:
        con.close()
        return jsonify({"error": "Attempt not found or already completed."}), 404

    question = con.execute("""
        SELECT id, question, option_a, option_b, option_c, option_d
        FROM questions WHERE quiz_id = ?
        ORDER BY id LIMIT 1 OFFSET ?
    """, (attempt["quiz_id"], attempt["current_index"])).fetchone()

    if not question:
        con.close()
        return jsonify({"error": "No more questions."}), 404

    # Start the 10-second countdown on the server when the question is first loaded.
    if attempt["started_at"] is None:
        con.execute(
            "UPDATE attempts SET started_at = ? WHERE id = ?",
            (datetime.now().timestamp(), attempt_id)
        )
        con.commit()

    total = con.execute(
        "SELECT COUNT(*) AS n FROM questions WHERE quiz_id = ?",
        (attempt["quiz_id"],)
    ).fetchone()["n"]

    result = {
        "attempt_id": attempt_id,
        "index": attempt["current_index"],
        "total": total,
        "title": attempt["title"],
        "question_id": question["id"],
        "question": question["question"],
        "options": {
            "A": question["option_a"],
            "B": question["option_b"],
            "C": question["option_c"],
            "D": question["option_d"]
        }
    }
    con.close()
    return jsonify(result)


@app.route("/api/attempt/<int:attempt_id>/answer", methods=["POST"])
@student_required
def submit_answer(attempt_id):
    data = request.get_json(silent=True) or {}
    selected = str(data.get("answer", "")).upper()
    if selected not in ["A", "B", "C", "D", "TIMEOUT"]:
        return jsonify({"error": "Choose an answer."}), 400

    con = db()
    attempt = get_owned_attempt(con, attempt_id)

    if not attempt or attempt["completed"]:
        con.close()
        return jsonify({"error": "Attempt not found or already completed."}), 404

    question = con.execute("""
        SELECT * FROM questions WHERE quiz_id = ?
        ORDER BY id LIMIT 1 OFFSET ?
    """, (attempt["quiz_id"], attempt["current_index"])).fetchone()

    if not question:
        con.close()
        return jsonify({"error": "Question not found."}), 404

    now = datetime.now().timestamp()
    started = attempt["started_at"] or now
    timed_out = now - started > 10.5

    if timed_out:
        selected = "TIMEOUT"

    is_correct = int(selected == question["correct"])
    con.execute("""
        INSERT OR REPLACE INTO answers
        (attempt_id, question_id, selected, is_correct)
        VALUES (?, ?, ?, ?)
    """, (attempt_id, question["id"], selected, is_correct))

    next_index = attempt["current_index"] + 1
    total = con.execute(
        "SELECT COUNT(*) AS n FROM questions WHERE quiz_id = ?",
        (attempt["quiz_id"],)
    ).fetchone()["n"]

    if next_index >= total:
        counts = con.execute("""
            SELECT
              SUM(is_correct) AS correct_count,
              COUNT(*) - SUM(is_correct) AS wrong_count
            FROM answers WHERE attempt_id = ?
        """, (attempt_id,)).fetchone()

        correct_count = counts["correct_count"] or 0
        wrong_count = counts["wrong_count"] or 0

        con.execute("""
            UPDATE attempts
            SET current_index = ?, score = ?, correct_count = ?,
                wrong_count = ?, completed = 1, started_at = NULL
            WHERE id = ?
        """, (next_index, correct_count, correct_count, wrong_count, attempt_id))
        con.commit()
        con.close()
        return jsonify({
            "finished": True,
            "correct": correct_count,
            "wrong": wrong_count,
            "score": correct_count,
            "total": total,
            "attempt_id": attempt_id
        })

    con.execute("""
        UPDATE attempts SET current_index = ?, started_at = NULL
        WHERE id = ?
    """, (next_index, attempt_id))
    con.commit()
    con.close()

    return jsonify({
        "finished": False,
        "correct": bool(is_correct),
        "timed_out": timed_out,
        "next_index": next_index
    })


@app.route("/api/leaderboard")
def leaderboard():
    con = db()
    rows = con.execute("""
        SELECT students.name, students.usn, quizzes.title,
               attempts.score, attempts.correct_count, attempts.wrong_count
        FROM attempts
        JOIN students ON students.id = attempts.student_id
        JOIN quizzes ON quizzes.id = attempts.quiz_id
        WHERE attempts.completed = 1
        ORDER BY attempts.score DESC, attempts.created_at ASC
        LIMIT 10
    """).fetchall()
    con.close()
    return jsonify([dict(row) for row in rows])


@app.route("/qr/<int:quiz_id>.png")
@organizer_required
def quiz_qr(quiz_id):
    con = db()
    quiz = con.execute("SELECT id FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
    con.close()
    if not quiz:
        abort(404)

    join_url = request.url_root.rstrip("/") + "/?join=" + str(quiz_id)
    qr = qrcode.make(join_url)
    image_bytes = io.BytesIO()
    qr.save(image_bytes, format="PNG")
    image_bytes.seek(0)
    return send_file(image_bytes, mimetype="image/png")


@app.route("/certificate/<int:attempt_id>")
@student_required
def certificate(attempt_id):
    con = db()
    attempt = con.execute("""
        SELECT attempts.*, students.name, students.usn, quizzes.title
        FROM attempts
        JOIN students ON students.id = attempts.student_id
        JOIN quizzes ON quizzes.id = attempts.quiz_id
        WHERE attempts.id = ? AND attempts.student_id = ?
          AND attempts.completed = 1
    """, (attempt_id, session["student_id"])).fetchone()
    con.close()

    if not attempt:
        abort(404)

    return render_template("index.html", certificate=dict(attempt))


if __name__ == "__main__":
    app.run(debug=True)
