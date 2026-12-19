
import os
import io
import json
import random
from datetime import datetime
from functools import wraps

import qrcode
from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, jsonify, send_file, abort
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user,
    login_required, logout_user, current_user
)
from werkzeug.security import generate_password_hash, check_password_hash
from reportlab.pdfgen import canvas

app = Flask(__name__)

app.config["SECRET_KEY"] = os.environ.get(
    "SECRET_KEY", "change-this-secret-before-deployment"
)
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///lns_quiz.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"


# ---------------- DATABASE MODELS ----------------

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="student")


class Quiz(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    difficulty = db.Column(db.String(30), default="Medium")
    duration = db.Column(db.Integer, default=10)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    active = db.Column(db.Boolean, default=True)


class Question(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quiz_id = db.Column(db.Integer, db.ForeignKey("quiz.id"))
    question = db.Column(db.Text, nullable=False)
    option_a = db.Column(db.String(300), nullable=False)
    option_b = db.Column(db.String(300), nullable=False)
    option_c = db.Column(db.String(300), nullable=False)
    option_d = db.Column(db.String(300), nullable=False)
    answer = db.Column(db.String(1), nullable=False)
    marks = db.Column(db.Integer, default=1)


class Result(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    quiz_id = db.Column(db.Integer, db.ForeignKey("quiz.id"))
    score = db.Column(db.Integer, default=0)
    correct = db.Column(db.Integer, default=0)
    incorrect = db.Column(db.Integer, default=0)
    total = db.Column(db.Integer, default=0)
    completed_at = db.Column(db.DateTime, default=datetime.utcnow)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ---------------- ACCESS CONTROL ----------------

def admin_required(func):
    @wraps(func)
    @login_required
    def wrapper(*args, **kwargs):
        if current_user.role != "admin":
            abort(403)
        return func(*args, **kwargs)
    return wrapper


# ---------------- HOME ----------------

@app.route("/")
def index():
    quizzes = Quiz.query.filter_by(active=True).order_by(
        Quiz.created_at.desc()
    ).all()
    return render_template("index.html", quizzes=quizzes)


# ---------------- REGISTER ----------------

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or len(password) < 8:
            flash("Enter all details. Password must have 8 characters.")
            return redirect(url_for("register"))

        if User.query.filter_by(email=email).first():
            flash("Email already registered.")
            return redirect(url_for("register"))

        user = User(
            name=name,
            email=email,
            password=generate_password_hash(password),
            role="student"
        )
        db.session.add(user)
        db.session.commit()

        login_user(user)
        return redirect(url_for("student_dashboard"))

    return render_template("auth.html", mode="register")


# ---------------- LOGIN ----------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()

        if user and check_password_hash(user.password, password):
            login_user(user)

            if user.role == "admin":
                return redirect(url_for("admin_dashboard"))

            return redirect(url_for("student_dashboard"))

        flash("Invalid email or password.")

    return render_template("auth.html", mode="login")


# ---------------- LOGOUT ----------------

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("index"))


# ---------------- STUDENT DASHBOARD ----------------

@app.route("/student")
@login_required
def student_dashboard():
    quizzes = Quiz.query.filter_by(active=True).all()
    results = Result.query.filter_by(user_id=current_user.id).all()

    return render_template(
        "student.html",
        quizzes=quizzes,
        results=results
    )


# ---------------- ADMIN DASHBOARD ----------------

@app.route("/admin")
@admin_required
def admin_dashboard():
    quizzes = Quiz.query.order_by(Quiz.created_at.desc()).all()
    students = User.query.filter_by(role="student").count()
    results = Result.query.count()

    return render_template(
        "admin.html",
        quizzes=quizzes,
        students=students,
        results=results
    )


# ---------------- CREATE QUIZ ----------------

@app.route("/create-quiz", methods=["GET", "POST"])
@admin_required
def create_quiz():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "")
        difficulty = request.form.get("difficulty", "Medium")

        try:
            questions = json.loads(request.form.get("questions", "[]"))
        except json.JSONDecodeError:
            flash("Questions must be valid JSON.")
            return redirect(url_for("create_quiz"))

        if not title or not isinstance(questions, list) or not questions:
            flash("Enter a quiz title and at least one question.")
            return redirect(url_for("create_quiz"))

        quiz = Quiz(
            title=title,
            description=description,
            difficulty=difficulty
        )
        db.session.add(quiz)
        db.session.flush()

        for item in questions:
            if not isinstance(item, dict):
                db.session.rollback()
                flash("Invalid question format.")
                return redirect(url_for("create_quiz"))

            required = [
                "question", "A", "B", "C", "D", "answer"
            ]

            if any(not str(item.get(k, "")).strip() for k in required):
                db.session.rollback()
                flash("Every question needs four options and an answer.")
                return redirect(url_for("create_quiz"))

            answer = str(item["answer"]).upper()

            if answer not in ["A", "B", "C", "D"]:
                db.session.rollback()
                flash("Answer must be A, B, C or D.")
                return redirect(url_for("create_quiz"))

            db.session.add(Question(
                quiz_id=quiz.id,
                question=str(item["question"]),
                option_a=str(item["A"]),
                option_b=str(item["B"]),
                option_c=str(item["C"]),
                option_d=str(item["D"]),
                answer=answer,
                marks=max(1, int(item.get("marks", 1)))
            ))

        db.session.commit()
        flash("Quiz successfully created!")
        return redirect(url_for("admin_dashboard"))

    return render_template("create_quiz.html")


# ---------------- QUIZ QR CODE ----------------

@app.route("/qr/<int:quiz_id>")
def quiz_qr(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)

    if not quiz or not quiz.active:
        abort(404)

    quiz_url = url_for("take_quiz", quiz_id=quiz.id, _external=True)

    qr = qrcode.make(quiz_url)
    image_buffer = io.BytesIO()
    qr.save(image_buffer, format="PNG")
    image_buffer.seek(0)

    return send_file(image_buffer, mimetype="image/png")


# ---------------- START QUIZ ----------------

@app.route("/quiz/<int:quiz_id>")
@login_required
def take_quiz(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)

    if not quiz or not quiz.active:
        abort(404)

    questions = Question.query.filter_by(quiz_id=quiz.id).all()

    if not questions:
        flash("This quiz has no questions.")
        return redirect(url_for("student_dashboard"))

    # Avoid duplicate attempts in this basic version.
    existing = Result.query.filter_by(
        user_id=current_user.id,
        quiz_id=quiz.id
    ).first()

    if existing:
        flash("You have already attempted this quiz.")
        return redirect(url_for("result", result_id=existing.id))

    return render_template(
        "take_quiz.html",
        quiz=quiz,
        questions=questions
    )


# ---------------- SUBMIT QUIZ ----------------

@app.route("/submit-quiz/<int:quiz_id>", methods=["POST"])
@login_required
def submit_quiz(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)

    if not quiz or not quiz.active:
        abort(404)

    existing = Result.query.filter_by(
        user_id=current_user.id,
        quiz_id=quiz.id
    ).first()

    if existing:
        return jsonify({"error": "Quiz already submitted."}), 409

    questions = Question.query.filter_by(quiz_id=quiz.id).all()
    answers = request.get_json(silent=True) or {}

    score = 0
    correct = 0
    incorrect = 0
    feedback = []

    for question in questions:
        selected = str(answers.get(str(question.id), "")).upper()

        if selected == question.answer:
            correct += 1
            score += question.marks
            is_correct = True
        else:
            incorrect += 1
            is_correct = False

        feedback.append({
            "question_id": question.id,
            "selected": selected,
            "correct_answer": question.answer,
            "correct": is_correct
        })

    result = Result(
        user_id=current_user.id,
        quiz_id=quiz.id,
        score=score,
        correct=correct,
        incorrect=incorrect,
        total=len(questions)
    )

    db.session.add(result)
    db.session.commit()

    return jsonify({
        "success": True,
        "result_id": result.id,
        "score": score,
        "correct": correct,
        "incorrect": incorrect,
        "total": len(questions),
        "feedback": feedback
    })


# ---------------- RESULT PAGE ----------------

@app.route("/result/<int:result_id>")
@login_required
def result(result_id):
    result = db.session.get(Result, result_id)

    if not result:
        abort(404)

    if result.user_id != current_user.id and current_user.role != "admin":
        abort(403)

    quiz = db.session.get(Quiz, result.quiz_id)

    return render_template(
        "result.html",
        result=result,
        quiz=quiz
    )


# ---------------- LEADERBOARD ----------------

@app.route("/leaderboard/<int:quiz_id>")
def leaderboard(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)

    if not quiz:
        abort(404)

    results = Result.query.filter_by(
        quiz_id=quiz_id
    ).order_by(
        Result.score.desc(),
        Result.completed_at.asc()
    ).limit(10).all()

    ranking = []

    for item in results:
        student = db.session.get(User, item.user_id)
        ranking.append({
            "name": student.name if student else "Student",
            "score": item.score,
            "correct": item.correct
        })

    return render_template(
        "leaderboard.html",
        quiz=quiz,
        ranking=ranking
    )


# ---------------- CERTIFICATE PDF ----------------

@app.route("/certificate/<int:result_id>")
@login_required
def certificate(result_id):
    item = db.session.get(Result, result_id)

    if not item:
        abort(404)

    if item.user_id != current_user.id and current_user.role != "admin":
        abort(403)

    student = db.session.get(User, item.user_id)
    quiz = db.session.get(Quiz, item.quiz_id)

    if not student or not quiz:
        abort(404)

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(700, 450))

    pdf.setStrokeColorRGB(0.2, 0.3, 0.8)
    pdf.setLineWidth(5)
    pdf.rect(20, 20, 660, 410)

    pdf.setFont("Helvetica-Bold", 30)
    pdf.drawCentredString(350, 365, "LNS CAMPUS QUIZ CHALLENGE")

    pdf.setFont("Helvetica-Bold", 25)
    pdf.drawCentredString(350, 300, "CERTIFICATE OF ACHIEVEMENT")

    pdf.setFont("Helvetica", 17)
    pdf.drawCentredString(350, 245, "This certificate is awarded to")

    pdf.setFont("Helvetica-Bold", 27)
    pdf.drawCentredString(350, 205, student.name)

    pdf.setFont("Helvetica", 15)
    pdf.drawCentredString(
        350, 160, "For participating in " + quiz.title
    )

    pdf.drawCentredString(
        350, 125,
        f"Score: {item.score} | Correct: {item.correct}"
    )

    pdf.setFont("Helvetica-Oblique", 12)
    pdf.drawCentredString(
        350, 65, "LNS • Learn • Compete • Win"
    )

    pdf.save()
    buffer.seek(0)

    return send_file(
        buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="LNS_Certificate.pdf"
    )


# ---------------- ADMIN QUIZ CONTROL ----------------

@app.route("/toggle-quiz/<int:quiz_id>", methods=["POST"])
@admin_required
def toggle_quiz(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)

    if not quiz:
        abort(404)

    quiz.active = not quiz.active
    db.session.commit()

    return redirect(url_for("admin_dashboard"))


# ---------------- INITIAL SETUP ----------------

def initialize_database():
    db.create_all()

    # Default administrator. Change this password after first login.
    if not User.query.filter_by(email="admin@lns.com").first():
        admin = User(
            name="LNS Organizer",
            email="admin@lns.com",
            password=generate_password_hash("LNSadmin123!"),
            role="admin"
        )
        db.session.add(admin)
        db.session.commit()


if __name__ == "__main__":
    with app.app_context():
        initialize_database()

    app.run(debug=True)
