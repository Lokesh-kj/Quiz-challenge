
import os
import io
import time
import secrets
import sqlite3
from functools import wraps

import qrcode
from flask import (
    Flask, render_template, request, jsonify,
    session, send_file
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "lns-change-this-secret")
DB_PATH = os.path.join(app.root_path, "database.db")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "lns123")
QUESTION_TIME = 10


# ---------------- DATABASE ----------------

def connect_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with connect_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS quizzes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            code TEXT UNIQUE NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quiz_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            option_a TEXT NOT NULL,
            option_b TEXT NOT NULL,
            option_c TEXT NOT NULL,
            option_d TEXT NOT NULL,
            correct_answer TEXT NOT NULL,
            FOREIGN KEY (quiz_id) REFERENCES quizzes(id)
        );

        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quiz_id INTEGER NOT NULL,
            student_name TEXT NOT NULL,
            usn TEXT,
            score INTEGER DEFAULT 0,
            correct INTEGER DEFAULT 0,
            wrong INTEGER DEFAULT 0,
            total INTEGER NOT NULL,
            completed INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (quiz_id) REFERENCES quizzes(id)
        );

        CREATE TABLE IF NOT EXISTS attempt_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id INTEGER NOT NULL,
            question_id INTEGER NOT NULL,
            selected_answer TEXT,
            is_correct INTEGER NOT NULL,
            FOREIGN KEY (attempt_id) REFERENCES attempts(id),
            FOREIGN KEY (question_id) REFERENCES questions(id),
            UNIQUE(attempt_id, question_id)
        );
        """)


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if not session.get("organizer"):
            return jsonify({"error": "Organizer login required."}), 401
        return function(*args, **kwargs)
    return wrapper


def get_attempt():
    attempt_id = session.get("attempt_id")
    if not attempt_id:
        return None

    with connect_db() as db:
        return db.execute(
            "SELECT * FROM attempts WHERE id=?",
            (attempt_id,)
        ).fetchone()


def public_questions(db, quiz_id):
    rows = db.execute("""
        SELECT id, question, option_a, option_b, option_c, option_d
        FROM questions
        WHERE quiz_id=?
        ORDER BY id
    """, (quiz_id,)).fetchall()

    return [
        {
            "id": q["id"],
            "question": q["question"],
            "options": {
                "A": q["option_a"],
                "B": q["option_b"],
                "C": q["option_c"],
                "D": q["option_d"]
            }
        }
        for q in rows
    ]


# ---------------- WEBSITE ----------------

@app.route("/")
def home():
    return render_template("index.html")


# ---------------- ORGANIZER ----------------

@app.route("/api/admin/login", methods=["POST"])
def admin_login():
    data = request.get_json(silent=True) or {}

    if data.get("password") != ADMIN_PASSWORD:
        return jsonify({"error": "Incorrect password."}), 401

    session["organizer"] = True
    return jsonify({"message": "Login successful."})


@app.route("/api/admin/logout", methods=["POST"])
def admin_logout():
    session.pop("organizer", None)
    return jsonify({"message": "Logged out."})


@app.route("/api/admin/quizzes")
@admin_required
def admin_quizzes():
    with connect_db() as db:
        rows = db.execute("""
            SELECT q.*,
            (SELECT COUNT(*) FROM questions WHERE quiz_id=q.id) AS question_count,
            (SELECT COUNT(*) FROM attempts
             WHERE quiz_id=q.id AND completed=1) AS participants
            FROM quizzes q
            ORDER BY q.id DESC
        """).fetchall()

    return jsonify([dict(row) for row in rows])


@app.route("/api/admin/quizzes", methods=["POST"])
@admin_required
def create_quiz():
    data = request.get_json(silent=True) or {}

    title = str(data.get("title", "")).strip()
    description = str(data.get("description", "")).strip()
    questions = data.get("questions", [])

    if not title:
        return jsonify({"error": "Enter a quiz title."}), 400

    if not isinstance(questions, list) or not 1 <= len(questions) <= 500:
        return jsonify({"error": "Add between 1 and 500 questions."}), 400

    clean_questions = []

    for number, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            return jsonify({"error": f"Invalid question {number}."}), 400

        question = str(q.get("question", "")).strip()
        options = q.get("options", {})
        answer = str(q.get("answer", "")).upper()

        if not question or not isinstance(options, dict):
            return jsonify({"error": f"Complete question {number}."}), 400

        values = [
            str(options.get(letter, "")).strip()
            for letter in ("A", "B", "C", "D")
        ]

        if not all(values) or answer not in ("A", "B", "C", "D"):
            return jsonify({
                "error": f"Question {number} needs four options and a correct answer."
            }), 400

        clean_questions.append((question, *values, answer))

    code = secrets.token_hex(3).upper()

    with connect_db() as db:
        while db.execute(
            "SELECT id FROM quizzes WHERE code=?", (code,)
        ).fetchone():
            code = secrets.token_hex(3).upper()

        cursor = db.execute(
            "INSERT INTO quizzes(title, description, code) VALUES(?,?,?)",
            (title, description, code)
        )
        quiz_id = cursor.lastrowid

        db.executemany("""
            INSERT INTO questions(
                quiz_id, question, option_a, option_b,
                option_c, option_d, correct_answer
            ) VALUES(?,?,?,?,?,?,?)
        """, [(quiz_id, *q) for q in clean_questions])

    return jsonify({
        "message": "Quiz created successfully.",
        "code": code,
        "title": title,
        "question_count": len(clean_questions)
    })


# ---------------- STUDENT JOIN ----------------

@app.route("/api/join", methods=["POST"])
def join_quiz():
    data = request.get_json(silent=True) or {}

    name = str(data.get("name", "")).strip()
    usn = str(data.get("usn", "")).strip()
    code = str(data.get("code", "")).strip().upper()

    if not name or not code:
        return jsonify({"error": "Enter your name and quiz code."}), 400

    with connect_db() as db:
        quiz = db.execute(
            "SELECT * FROM quizzes WHERE code=?", (code,)
        ).fetchone()

        if not quiz:
            return jsonify({"error": "Quiz code not found."}), 404

        questions = public_questions(db, quiz["id"])

        if not questions:
            return jsonify({"error": "This quiz has no questions."}), 400

        cursor = db.execute("""
            INSERT INTO attempts(quiz_id, student_name, usn, total)
            VALUES(?,?,?,?)
        """, (quiz["id"], name, usn, len(questions)))

        attempt_id = cursor.lastrowid

    session["attempt_id"] = attempt_id
    session["question_index"] = 0
    session["question_started"] = time.time()

    return jsonify({
        "message": "Joined successfully.",
        "attempt_id": attempt_id,
        "quiz_title": quiz["title"],
        "questions": questions,
        "question_time": QUESTION_TIME
    })


# ---------------- ANSWER CHECKING ----------------

@app.route("/api/answer", methods=["POST"])
def submit_answer():
    attempt = get_attempt()

    if not attempt or attempt["completed"]:
        return jsonify({"error": "Quiz session not found."}), 403

    data = request.get_json(silent=True) or {}
    question_id = data.get("question_id")
    selected = data.get("answer")

    index = session.get("question_index", 0)
    started = session.get("question_started")

    if not started:
        return jsonify({"error": "Question timer not started."}), 400

    if time.time() - started > QUESTION_TIME + 0.5:
        selected = None

    if selected is not None:
        selected = str(selected).upper()

    if selected not in ("A", "B", "C", "D", None):
        return jsonify({"error": "Invalid answer."}), 400

    with connect_db() as db:
        questions = db.execute("""
            SELECT id, correct_answer FROM questions
            WHERE quiz_id=? ORDER BY id
        """, (attempt["quiz_id"],)).fetchall()

        if index >= len(questions):
            return jsonify({"error": "Quiz already finished."}), 400

        expected = questions[index]

        if question_id != expected["id"]:
            return jsonify({"error": "Unexpected question."}), 400

        previous = db.execute("""
            SELECT id FROM attempt_answers
            WHERE attempt_id=? AND question_id=?
        """, (attempt["id"], question_id)).fetchone()

        if previous:
            return jsonify({"error": "Question already answered."}), 409

        correct_answer = expected["correct_answer"]
        is_correct = selected == correct_answer

        db.execute("""
            INSERT INTO attempt_answers(
                attempt_id, question_id, selected_answer, is_correct
            ) VALUES(?,?,?,?)
        """, (attempt["id"], question_id, selected, int(is_correct)))

    return jsonify({
        "correct": is_correct,
        "correct_answer": correct_answer,
        "timed_out": selected is None
    })


# ---------------- NEXT QUESTION ----------------

@app.route("/api/next", methods=["POST"])
def next_question():
    attempt = get_attempt()

    if not attempt or attempt["completed"]:
        return jsonify({"error": "Quiz session not found."}), 403

    index = session.get("question_index", 0)

    with connect_db() as db:
        questions = db.execute("""
            SELECT id FROM questions
            WHERE quiz_id=? ORDER BY id
        """, (attempt["quiz_id"],)).fetchall()

        if index >= len(questions):
            return jsonify({"error": "No more questions."}), 400

        previous_id = questions[index]["id"]

        answered = db.execute("""
            SELECT id FROM attempt_answers
            WHERE attempt_id=? AND question_id=?
        """, (attempt["id"], previous_id)).fetchone()

        if not answered:
            return jsonify({"error": "Answer the current question first."}), 400

        next_index = index + 1

        if next_index >= len(questions):
            return jsonify({"finished": True})

        next_id = questions[next_index]["id"]
        question = db.execute("""
            SELECT id, question, option_a, option_b, option_c, option_d
            FROM questions WHERE id=?
        """, (next_id,)).fetchone()

    session["question_index"] = next_index
    session["question_started"] = time.time()

    return jsonify({
        "finished": False,
        "question": {
            "id": question["id"],
            "question": question["question"],
            "options": {
                "A": question["option_a"],
                "B": question["option_b"],
                "C": question["option_c"],
                "D": question["option_d"]
            }
        },
        "index": next_index
    })


# ---------------- FINISH QUIZ ----------------

@app.route("/api/finish", methods=["POST"])
def finish_quiz():
    attempt = get_attempt()

    if not attempt:
        return jsonify({"error": "Attempt not found."}), 403

    if attempt["completed"]:
        return jsonify({"error": "This quiz is already completed."}), 400

    with connect_db() as db:
        stats = db.execute("""
            SELECT COUNT(*) AS correct_count
            FROM attempt_answers
            WHERE attempt_id=? AND is_correct=1
        """, (attempt["id"],)).fetchone()

        answered = db.execute("""
            SELECT COUNT(*) AS answered_count
            FROM attempt_answers
            WHERE attempt_id=?
        """, (attempt["id"],)).fetchone()

        correct = stats["correct_count"]
        total = attempt["total"]
        wrong = total - correct

        db.execute("""
            UPDATE attempts
            SET score=?, correct=?, wrong=?, completed=1
            WHERE id=?
        """, (correct, correct, wrong, attempt["id"]))

        result = db.execute("""
            SELECT a.*, q.title, q.code
            FROM attempts a
            JOIN quizzes q ON q.id=a.quiz_id
            WHERE a.id=?
        """, (attempt["id"],)).fetchone()

    session.pop("attempt_id", None)
    session.pop("question_index", None)
    session.pop("question_started", None)

    return jsonify({
        "name": result["student_name"],
        "title": result["title"],
        "code": result["code"],
        "score": correct,
        "correct": correct,
        "wrong": wrong,
        "total": total
    })


# ---------------- LEADERBOARD ----------------

@app.route("/api/leaderboard/<code>")
def get_leaderboard(code):
    with connect_db() as db:
        quiz = db.execute(
            "SELECT id, title FROM quizzes WHERE code=?",
            (code.upper(),)
        ).fetchone()

        if not quiz:
            return jsonify({"error": "Quiz not found."}), 404

        results = db.execute("""
            SELECT student_name, usn, score, correct, wrong, total
            FROM attempts
            WHERE quiz_id=? AND completed=1
            ORDER BY score DESC, created_at ASC, id ASC
            LIMIT 10
        """, (quiz["id"],)).fetchall()

    return jsonify({
        "title": quiz["title"],
        "results": [dict(row) for row in results]
    })


# ---------------- QR CODE ----------------

@app.route("/qr/<code>")
@admin_required
def make_qr(code):
    with connect_db() as db:
        quiz = db.execute(
            "SELECT code FROM quizzes WHERE code=?", (code.upper(),)
        ).fetchone()

    if not quiz:
        return "Quiz not found", 404

    join_url = request.url_root.rstrip("/") + "/?code=" + code.upper()

    qr = qrcode.make(join_url)
    buffer = io.BytesIO()
    qr.save(buffer, format="PNG")
    buffer.seek(0)

    return send_file(buffer, mimetype="image/png")


# ---------------- START ----------------

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)
