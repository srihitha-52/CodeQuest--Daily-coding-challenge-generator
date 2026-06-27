from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from flask_mysqldb import MySQL
import MySQLdb
import config
import subprocess
import tempfile
import os
import sys
import random
from datetime import date, timedelta

app = Flask(__name__)
app.secret_key = "your_secret_key"
app.config["SESSION_PERMANENT"] = True        
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=1)  

app.config["MYSQL_HOST"]     = config.MYSQL_HOST
app.config["MYSQL_USER"]     = config.MYSQL_USER
app.config["MYSQL_PASSWORD"] = config.MYSQL_PASSWORD
app.config["MYSQL_DB"]       = config.MYSQL_DB

mysql = MySQL(app)


# ── Helpers ──────────────────────────────────────────────────────────────────

def fetch_problems_list():
    cur = mysql.connection.cursor()
    cur.execute("SELECT * FROM problems")
    rows = cur.fetchall()
    cur.close()
    return [
        {
            "id": r[0], "title": r[1], "topic": r[2],
            "difficulty": r[3], "problem_statement": r[4],
            "explanation": r[5], "input_format": r[6],
            "output_format": r[7], 
        }
        for r in rows
    ]


def fetch_problem_by_id(id):
    cur = mysql.connection.cursor()
    cur.execute("SELECT * FROM problems WHERE id=%s", (id,))
    r = cur.fetchone()
    cur.close()
    if not r:
        return None
    return {
        "id": r[0], "title": r[1], "topic": r[2],
        "difficulty": r[3], "problem_statement": r[4],
        "explanation": r[5], "input_format": r[6],
        "output_format": r[7], 
    }


def fetch_test_cases(problem_id, sample_only=True):
    cur = mysql.connection.cursor()
    if sample_only:
        cur.execute(
            "SELECT id, input_data, expected_output, is_sample, is_hidden "
            "FROM test_cases WHERE problem_id=%s AND is_sample=1 AND is_hidden=0",
            (problem_id,)
        )
    else:
        cur.execute(
            "SELECT id, input_data, expected_output, is_sample, is_hidden "
            "FROM test_cases WHERE problem_id=%s",
            (problem_id,)
        )
    rows = cur.fetchall()
    cur.close()
    return [
        {
            "id": r[0], "input_data": r[1],
            "expected_output": r[2], "is_sample": r[3], "is_hidden": r[4],
        }
        for r in rows
    ]


def get_solved_ids(user_id):
    cur = mysql.connection.cursor()
    cur.execute(
        "SELECT DISTINCT problem_id FROM submissions "
        "WHERE user_id=%s AND status='accepted'",
        (user_id,)
    )
    ids = {row[0] for row in cur.fetchall()}
    cur.close()
    return ids


def get_problems_solved_count(user_id):
    cur = mysql.connection.cursor()
    cur.execute(
        "SELECT COUNT(DISTINCT problem_id) FROM submissions "
        "WHERE user_id=%s AND status='accepted'",
        (user_id,)
    )
    result = cur.fetchone()
    cur.close()
    return result[0] if result else 0


def get_user_streak(user_id):
    cur = mysql.connection.cursor()
    cur.execute(
        "SELECT DISTINCT DATE(submitted_at) FROM submissions "
        "WHERE user_id=%s AND status='accepted' "
        "ORDER BY DATE(submitted_at) DESC",
        (user_id,)
    )
    rows = cur.fetchall()
    cur.close()

    if not rows:
        return 0

    streak = 0
    check  = date.today()
    for (d,) in rows:
        if d == check:
            streak += 1
            from datetime import timedelta
            check = check - timedelta(days=1)
        else:
            break
    return streak


# ── Normalize output for comparison ─────────────────────────────────────────

def normalize(text):
    import re
    text = str(text).strip().lower()
    text = re.sub(r'[\s\[\]\(\)\{\},]', '', text)
    return text


# ── Code runner ──────────────────────────────────────────────────────────────

def run_code_against_cases(code, language, test_cases):
    results      = []
    suffix_map   = {"python": ".py", "java": ".java", "cpp": ".cpp", "javascript": ".js"}
    suffix       = suffix_map.get(language, ".py")
    compile_done = False   # compile once for C++/Java
    exe_file     = None
    java_dir     = None

    # ── One-time compile for C++ / Java ──────────────────────────────────────
    if language == "cpp":
        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".cpp", delete=False) as f:
                f.write(code)
                src_file = f.name
            exe_file = src_file.replace(".cpp", "")
            cr = subprocess.run(
                ["g++", "-o", exe_file, src_file],
                capture_output=True, text=True, timeout=15
            )
            os.unlink(src_file)
            if cr.returncode != 0:
                err = "Compilation Error:\n" + cr.stderr.strip()
                return [{"input": tc["input_data"], "expected": tc["expected_output"],
                         "actual": err, "passed": False, "error": err}
                        for tc in test_cases], 0
            compile_done = True
        except Exception as e:
            err = f"Compilation failed: {e}"
            return [{"input": tc["input_data"], "expected": tc["expected_output"],
                     "actual": err, "passed": False, "error": err}
                    for tc in test_cases], 0

    elif language == "java":
        try:
            java_dir  = tempfile.mkdtemp()
            java_file = os.path.join(java_dir, "Solution.java")
            with open(java_file, "w") as jf:
                jf.write(code)
            cr = subprocess.run(
                ["javac", java_file],
                capture_output=True, text=True, timeout=15
            )
            if cr.returncode != 0:
                err = "Compilation Error:\n" + cr.stderr.strip()
                return [{"input": tc["input_data"], "expected": tc["expected_output"],
                         "actual": err, "passed": False, "error": err}
                        for tc in test_cases], 0
            compile_done = True
        except Exception as e:
            err = f"Compilation failed: {e}"
            return [{"input": tc["input_data"], "expected": tc["expected_output"],
                     "actual": err, "passed": False, "error": err}
                    for tc in test_cases], 0

    # ── Run each test case ───────────────────────────────────────────────────
    for tc in test_cases:
        input_data = str(tc["input_data"])
        expected   = str(tc["expected_output"]).strip()
        code_file  = None

        try:
            if language == "python":
                with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
                    f.write(code)
                    code_file = f.name
                cmd = [sys.executable, code_file]

            elif language == "javascript":
                with tempfile.NamedTemporaryFile(mode="w", suffix=".js", delete=False) as f:
                    f.write(code)
                    code_file = f.name
                cmd = ["node", code_file]

            elif language == "cpp":
                cmd = [exe_file]

            elif language == "java":
                cmd = ["java", "-cp", java_dir, "Solution"]

            else:
                with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
                    f.write(code)
                    code_file = f.name
                cmd = [sys.executable, code_file]

            proc   = subprocess.run(cmd, input=input_data,
                                    capture_output=True, text=True, timeout=5)
            actual = proc.stdout.strip()
            stderr = proc.stderr.strip()
            passed = normalize(actual) == normalize(expected)

            results.append({
                "input":    input_data,
                "expected": expected,
                "actual":   actual if actual else stderr,
                "passed":   passed,
                "error":    stderr if stderr else None,
            })

        except subprocess.TimeoutExpired:
            results.append({
                "input": input_data, "expected": expected,
                "actual": "Time Limit Exceeded", "passed": False, "error": "TLE",
            })
        except Exception as e:
            results.append({
                "input": input_data, "expected": expected,
                "actual": str(e), "passed": False, "error": str(e),
            })
        finally:
            if code_file:
                try: os.unlink(code_file)
                except: pass

    # ── Cleanup compiled artifacts ───────────────────────────────────────────
    if exe_file:
        try: os.unlink(exe_file)
        except: pass

    passed_count = sum(1 for r in results if r["passed"])
    return results, passed_count


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def home():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    # ── If already logged in, skip login page ────────────────────────────────
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]
        cur = mysql.connection.cursor()
        cur.execute(
            "SELECT * FROM users WHERE username=%s AND password=%s",
            (username, password)
        )
        user = cur.fetchone()
        cur.close()
        if user:
            session.permanent = True          # ← makes session survive browser close
            session["user_id"]  = user[0]
            session["username"] = user[1]
            return redirect(url_for("dashboard"))
        return render_template("login.html", error="Invalid username or password.")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form["username"]
        email    = request.form["email"]
        password = request.form["password"]
        cur = mysql.connection.cursor()
        cur.execute("SELECT * FROM users WHERE username=%s", (username,))
        if cur.fetchone():
            cur.close()
            return render_template("register.html", error="Username already taken.")
        cur.execute(
            "INSERT INTO users (username, email, password) VALUES(%s, %s, %s)",
            (username, email, password)
        )
        mysql.connection.commit()
        cur.close()
        return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    solved_count = get_problems_solved_count(session["user_id"])
    streak       = get_user_streak(session["user_id"])

    cur = mysql.connection.cursor()
    cur.execute(
        """
        SELECT s.id, s.verdict, s.status, s.language, s.submitted_at,
               p.title, p.difficulty
        FROM submissions s
        JOIN problems p ON s.problem_id = p.id
        WHERE s.user_id = %s
        ORDER BY s.submitted_at DESC
        LIMIT 5
        """,
        (session["user_id"],)
    )
    rows = cur.fetchall()
    cur.close()

    recent_submissions = [
        {
            "id":           r[0],
            "verdict":      r[1],
            "status":       r[2],
            "language":     r[3],
            "submitted_at": r[4].strftime("%b %d, %Y · %H:%M") if r[3] else "—",
            "title":        r[5],
            "difficulty":   r[6],
        }
        for r in rows
    ]

    return render_template("dashboard.html",
                           solved_count=solved_count,
                           streak=streak,
                           recent_submissions=recent_submissions)


@app.route("/problems")
def problems():
    if "user_id" not in session:
        return redirect(url_for("login"))
    all_problems = fetch_problems_list()
    solved_ids   = get_solved_ids(session["user_id"])
    return render_template("problems.html",
                           problems=all_problems,
                           solved_ids=solved_ids)


@app.route("/problem/<int:id>")
def problem(id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    prob         = fetch_problem_by_id(id)
    sample_cases = fetch_test_cases(id, sample_only=True)
    all_cases    = fetch_test_cases(id, sample_only=False)
    hidden_count = sum(1 for c in all_cases if c["is_hidden"])
    return render_template(
        "problem_detail.html",
        problem=prob,
        sample_cases=sample_cases,
        hidden_count=hidden_count,
    )


@app.route("/run", methods=["POST"])
def run():
    if "user_id" not in session:
        return jsonify({"error": "Not logged in"}), 401

    data       = request.get_json()
    code       = data.get("code", "").strip()
    language   = data.get("language", "python")
    problem_id = data.get("problem_id")

    if not code:
        return jsonify({"error": "No code provided"}), 400

    sample_cases          = fetch_test_cases(problem_id, sample_only=True)
    results, passed_count = run_code_against_cases(code, language, sample_cases)

    return jsonify({
        "output":  "\n".join(r["actual"] for r in results),
        "results": results,
        "passed":  passed_count,
        "total":   len(results),
    })


@app.route("/submit", methods=["POST"])
def submit():
    if "user_id" not in session:
        return jsonify({"error": "Not logged in"}), 401

    data       = request.get_json()
    code       = data.get("code", "").strip()
    language   = data.get("language", "python")
    problem_id = data.get("problem_id")

    if not code:
        return jsonify({"error": "No code provided"}), 400

    all_cases             = fetch_test_cases(problem_id, sample_only=False)
    results, passed_count = run_code_against_cases(code, language, all_cases)
    total                 = len(all_cases)

    # ── Tag each result with is_hidden ───────────────────────────────────────
    for i, tc in enumerate(all_cases):
        if i < len(results):
            results[i]['is_hidden'] = bool(tc.get('is_hidden', 0))

    # ── Determine verdict ────────────────────────────────────────────────────
    verdict = "Accepted"
    error_msg = ""
    for r in results:
        if r.get("error") == "TLE":
            verdict = "Time Limit Exceeded"; error_msg = "Your code exceeded the time limit."; break
        if r.get("error") == "Compilation Error":
            verdict = "Compilation Error"; error_msg = r.get("actual", ""); break
        if r.get("error") and not r["passed"]:
            verdict = "Runtime Error"; error_msg = r.get("actual", ""); break
    if verdict == "Accepted" and passed_count < total:
        verdict = "Wrong Answer"

    status = "accepted" if verdict == "Accepted" else "rejected"

    cur = mysql.connection.cursor()
    cur.execute(
        """
        INSERT INTO submissions
            (user_id, problem_id, language, code, verdict, status)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (session["user_id"], problem_id, language, code, verdict, status)
    )
    mysql.connection.commit()
    cur.close()

    return jsonify({
        "status":  status,
        "verdict": verdict,
        "passed":  passed_count,
        "total":   total,
        "error":   error_msg,
        "results": results,
    })

@app.route("/statistics")
def statistics():
    if "user_id" not in session:
        return redirect(url_for("login"))

    cur = mysql.connection.cursor()

    # ── Total solved ──────────────────────────────────────────────────────────
    cur.execute(
        "SELECT COUNT(DISTINCT problem_id) FROM submissions "
        "WHERE user_id=%s AND status='accepted'",
        (session["user_id"],)
    )
    total_solved = cur.fetchone()[0] or 0

    # ── Solved by difficulty ──────────────────────────────────────────────────
    cur.execute(
        """
        SELECT p.difficulty, COUNT(DISTINCT s.problem_id)
        FROM submissions s
        JOIN problems p ON s.problem_id = p.id
        WHERE s.user_id=%s AND s.status='accepted'
        GROUP BY p.difficulty
        """,
        (session["user_id"],)
    )
    diff_rows = {r[0]: r[1] for r in cur.fetchall()}
    easy_solved   = diff_rows.get("Easy",   0)
    medium_solved = diff_rows.get("Medium", 0)
    hard_solved   = diff_rows.get("Hard",   0)

    # ── Total problems per difficulty ─────────────────────────────────────────
    cur.execute("SELECT difficulty, COUNT(*) FROM problems GROUP BY difficulty")
    diff_total = {r[0]: r[1] for r in cur.fetchall()}
    easy_total   = diff_total.get("Easy",   0)
    medium_total = diff_total.get("Medium", 0)
    hard_total   = diff_total.get("Hard",   0)

    # ── Solved by topic ───────────────────────────────────────────────────────
    cur.execute(
        """
        SELECT p.topic, COUNT(DISTINCT s.problem_id)
        FROM submissions s
        JOIN problems p ON s.problem_id = p.id
        WHERE s.user_id=%s AND s.status='accepted'
        GROUP BY p.topic
        """,
        (session["user_id"],)
    )
    topic_solved = {r[0]: r[1] for r in cur.fetchall()}

    # ── Total problems per topic ──────────────────────────────────────────────
    cur.execute("SELECT topic, COUNT(*) FROM problems GROUP BY topic")
    topic_total = {r[0]: r[1] for r in cur.fetchall()}

    topics = []
    for topic, total in topic_total.items():
        solved = topic_solved.get(topic, 0)
        topics.append({
            "name":    topic,
            "solved":  solved,
            "total":   total,
            "percent": round((solved / total) * 100) if total else 0,
        })
    topics.sort(key=lambda x: x["name"])

    # ── Submission stats ──────────────────────────────────────────────────────
    cur.execute(
        "SELECT COUNT(*) FROM submissions WHERE user_id=%s",
        (session["user_id"],)
    )
    total_submissions = cur.fetchone()[0] or 0

    cur.execute(
        "SELECT COUNT(*) FROM submissions WHERE user_id=%s AND status='accepted'",
        (session["user_id"],)
    )
    accepted_submissions = cur.fetchone()[0] or 0

    accuracy = round((accepted_submissions / total_submissions) * 100) \
               if total_submissions else 0

    # ── Streak ────────────────────────────────────────────────────────────────
    streak = get_user_streak(session["user_id"])

    # ── Max streak ever ───────────────────────────────────────────────────────
    cur.execute(
        "SELECT DISTINCT DATE(submitted_at) FROM submissions "
        "WHERE user_id=%s AND status='accepted' "
        "ORDER BY DATE(submitted_at) ASC",
        (session["user_id"],)
    )
    all_days = [r[0] for r in cur.fetchall()]
    max_streak = 0
    cur_streak = 0
    for i, d in enumerate(all_days):
        if i == 0:
            cur_streak = 1
        else:
            if d == all_days[i-1] + timedelta(days=1):
                cur_streak += 1
            else:
                cur_streak = 1
        max_streak = max(max_streak, cur_streak)

    # ── Solved today ──────────────────────────────────────────────────────────
    cur.execute(
        "SELECT COUNT(*) FROM submissions "
        "WHERE user_id=%s AND DATE(submitted_at)=CURDATE()",
        (session["user_id"],)
    )
    solved_today = cur.fetchone()[0] or 0

    # ── Contests participated ─────────────────────────────────────────────────  ← ADD HERE
    cur.execute(
    """
    SELECT COUNT(DISTINCT DATE_FORMAT(submitted_at, '%%Y-%%m-%%d %%H:%%i'))
    FROM submissions
    WHERE user_id=%s AND is_contest=1
    """,
    (session["user_id"],)
    )
    contests_participated = cur.fetchone()[0] or 0
    cur.close()   # ← BEFORE this line
    # ── Badge definitions and unlock logic ────────────────────────────────────
    all_badges = [
        # Solving milestones
        { "id":"first_solve",  "icon":"🎯", "name":"First Blood",
          "desc":"Solve your first problem",
          "unlocked": total_solved >= 1 },
        { "id":"solve5",       "icon":"⭐", "name":"Getting Started",
          "desc":"Solve 5 problems",
          "unlocked": total_solved >= 5 },
        { "id":"solve10",      "icon":"🌟", "name":"Problem Solver",
          "desc":"Solve 10 problems",
          "unlocked": total_solved >= 10 },
        { "id":"solve25",      "icon":"💫", "name":"On a Roll",
          "desc":"Solve 25 problems",
          "unlocked": total_solved >= 25 },
        { "id":"solve50",      "icon":"🏅", "name":"Half Century",
          "desc":"Solve 50 problems",
          "unlocked": total_solved >= 50 },
        { "id":"solve_all",    "icon":"🏆", "name":"CodeQuest Master",
          "desc":"Solve all problems",
          "unlocked": total_solved >= (easy_total+medium_total+hard_total) and total_solved > 0 },
        # Streak badges
        { "id":"streak3",      "icon":"🔥", "name":"On Fire",
          "desc":"Maintain a 3-day streak",
          "unlocked": max_streak >= 3 },
        { "id":"streak7",      "icon":"🌊", "name":"Week Warrior",
          "desc":"Maintain a 7-day streak",
          "unlocked": max_streak >= 7 },
        { "id":"streak30",     "icon":"⚡", "name":"Unstoppable",
          "desc":"Maintain a 30-day streak",
          "unlocked": max_streak >= 30 },
        # Difficulty badges
        { "id":"easy_sweep",   "icon":"🌱", "name":"Easy Peasy",
          "desc":"Solve all Easy problems",
          "unlocked": easy_solved >= easy_total and easy_total > 0 },
        { "id":"medium_sweep", "icon":"🌿", "name":"Rising Up",
          "desc":"Solve all Medium problems",
          "unlocked": medium_solved >= medium_total and medium_total > 0 },
        { "id":"hard_sweep",   "icon":"🌳", "name":"Hard Hitter",
          "desc":"Solve all Hard problems",
          "unlocked": hard_solved >= hard_total and hard_total > 0 },
        # Topic badges
        { "id":"array_master", "icon":"📊", "name":"Array Ace",
          "desc":"Solve all Array problems",
          "unlocked": topic_solved.get("Array",0) >= topic_total.get("Array",1) and topic_total.get("Array",0)>0 },
        { "id":"string_master","icon":"🔤", "name":"String Wizard",
          "desc":"Solve all String problems",
          "unlocked": topic_solved.get("String",0) >= topic_total.get("String",1) and topic_total.get("String",0)>0 },
        { "id":"stack_master", "icon":"📚", "name":"Stack Pro",
          "desc":"Solve all Stack problems",
          "unlocked": topic_solved.get("Stack",0) >= topic_total.get("Stack",1) and topic_total.get("Stack",0)>0 },
        { "id":"tree_master",  "icon":"🌲", "name":"Tree Whisperer",
          "desc":"Solve all Tree problems",
          "unlocked": topic_solved.get("Tree",0) >= topic_total.get("Tree",1) and topic_total.get("Tree",0)>0 },
        # Accuracy badges
        { "id":"perfect10",    "icon":"💎", "name":"Sharp Shooter",
          "desc":"Achieve 80%+ accuracy over 10+ submissions",
          "unlocked": accuracy >= 80 and total_submissions >= 10 },
        { "id":"daily_grind",  "icon":"⏰", "name":"Daily Grinder",
          "desc":"Solve a problem today",
          "unlocked": solved_today >= 1 },
        { "id":"contest1",  "icon":"🏟️", "name":"Contest Debut",
          "desc":"Participate in your first timed test",
          "unlocked": contests_participated >= 1 },
        { "id":"contest5",  "icon":"🎖️", "name":"Regular Contender",
          "desc":"Participate in 5 timed tests",
          "unlocked": contests_participated >= 5 },
        { "id":"contest10", "icon":"🥇", "name":"Contest Champion",
          "desc":"Participate in 10 timed tests",
          "unlocked": contests_participated >= 10 },
    ]

    unlocked_count = sum(1 for b in all_badges if b["unlocked"])

    return render_template("statistics.html",
        total_solved         = total_solved,
        easy_solved          = easy_solved,   easy_total   = easy_total,
        medium_solved        = medium_solved, medium_total = medium_total,
        hard_solved          = hard_solved,   hard_total   = hard_total,
        topics               = topics,
        total_submissions    = total_submissions,
        accepted_submissions = accepted_submissions,
        accuracy             = accuracy,
        streak               = streak,
        max_streak           = max_streak,
        solved_today         = solved_today,
        badges               = all_badges,
        unlocked_count       = unlocked_count,
        contests_participated = contests_participated,   # ← new
    )


@app.route("/daily")
def daily():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template("daily.html")


@app.route("/daily/generate")
def daily_generate():
    if "user_id" not in session:
        return jsonify({"error": "Not logged in"}), 401

    topic      = request.args.get("topic", "").strip()
    difficulty = request.args.get("difficulty", "").strip()

    cur = mysql.connection.cursor()
    query  = "SELECT * FROM problems WHERE 1=1"
    params = []
    if topic:
        query += " AND topic=%s";      params.append(topic)
    if difficulty:
        query += " AND difficulty=%s"; params.append(difficulty)

    cur.execute(query, params)
    rows = cur.fetchall()
    cur.close()

    if not rows:
        return jsonify({"error": "no_results"})

    r = random.choice(rows)
    return jsonify({
        "id":                r[0],
        "title":             r[1],
        "topic":             r[2],
        "difficulty":        r[3],
        "problem_statement": r[4],
        "explanation":       r[5],
        "input_format":      r[6],
        "output_format":     r[7],
    })


@app.route('/solution/<int:submission_id>')
def view_solution(submission_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    cur = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
    cur.execute("""
        SELECT s.*, p.title, p.difficulty
        FROM submissions s
        JOIN problems p ON s.problem_id = p.id
        WHERE s.id=%s
        AND s.user_id=%s
    """, (submission_id, session['user_id']))

    submission = cur.fetchone()

    if not submission:
        flash("Solution not found.")
        return redirect(url_for('dashboard'))

    return render_template(
        'solution.html',
        submission=submission
    )

@app.route("/check_solved/<int:problem_id>")
def check_solved(problem_id):
    if "user_id" not in session:
        return jsonify({"solved": False})
    cur = mysql.connection.cursor()
    cur.execute(
        "SELECT id FROM submissions WHERE user_id=%s AND problem_id=%s AND status='accepted'",
        (session["user_id"], problem_id)
    )
    solved = cur.fetchone() is not None
    cur.close()
    return jsonify({"solved": solved})

import json

@app.route("/test/start", methods=["POST"])
def test_start():
    if "user_id" not in session:
        return jsonify({"error": "Not logged in"}), 401

    data       = request.get_json()
    topic      = data.get("topic", "")
    difficulty = data.get("difficulty", "")
    count      = int(data.get("count", 2))
    minutes    = int(data.get("minutes", 60))

    cur = mysql.connection.cursor()
    query  = "SELECT * FROM problems WHERE 1=1"
    params = []
    if topic:
        query += " AND topic=%s";      params.append(topic)
    if difficulty:
        query += " AND difficulty=%s"; params.append(difficulty)
    cur.execute(query, params)
    rows = cur.fetchall()
    cur.close()

    if len(rows) < count:
        return jsonify({"error": f"Not enough problems. Found {len(rows)}, need {count}."}), 400

    import random
    selected = random.sample(rows, count)
    problems = [
        {
            "id": r[0], "title": r[1], "topic": r[2],
            "difficulty": r[3], "problem_statement": r[4],
            "explanation": r[5], "input_format": r[6],
            "output_format": r[7], "constraints": r[8],
        }
        for r in selected
    ]

    # Store test session in Flask session
    session["test_problems"] = problems
    session["test_minutes"]  = minutes
    session["test_started"]  = True

    return jsonify({"redirect": "/test/arena"})


@app.route("/test/arena")
def test_arena():
    if "user_id" not in session:
        return redirect(url_for("login"))
    if not session.get("test_started"):
        return redirect(url_for("daily"))

    problems = session.get("test_problems", [])
    minutes  = session.get("test_minutes", 60)

    # Fetch sample test cases for each problem
    test_cases = {}
    for p in problems:
        test_cases[p["id"]] = fetch_test_cases(p["id"], sample_only=True)

    return render_template("test_arena.html",
        problems   = problems,
        minutes    = minutes,
        test_cases = test_cases,
    )


@app.route("/test/submit_all", methods=["POST"])
def test_submit_all():
    if "user_id" not in session:
        return jsonify({"error": "Not logged in"}), 401

    data         = request.get_json()
    submissions  = data.get("submissions", [])   # [{problem_id, code, language}]
    time_taken   = data.get("time_taken", 0)     # seconds used

    results = []
    total_passed = 0

    for sub in submissions:
        problem_id = sub.get("problem_id")
        code       = sub.get("code", "").strip()
        language   = sub.get("language", "python")

        if not code:
            results.append({
                "problem_id": problem_id,
                "title":      sub.get("title", ""),
                "status":     "not_attempted",
                "verdict":    "Not Attempted",
                "passed":     0,
                "total":      0,
            })
            continue

        all_cases             = fetch_test_cases(problem_id, sample_only=False)
        res, passed_count     = run_code_against_cases(code, language, all_cases)
        total                 = len(all_cases)

        verdict = "Accepted"
        error_msg = ""
        for r in res:
            if r.get("error") == "TLE":
                verdict = "Time Limit Exceeded"; error_msg = "TLE"; break
            if r.get("error") == "Compilation Error":
                verdict = "Compilation Error"; error_msg = r.get("actual",""); break
            if r.get("error") and not r["passed"]:
                verdict = "Runtime Error"; error_msg = r.get("actual",""); break
        if verdict == "Accepted" and passed_count < total:
            verdict = "Wrong Answer"

        status = "accepted" if verdict == "Accepted" else "rejected"
        if status == "accepted":
            total_passed += 1

        # Save to submissions table
        cur = mysql.connection.cursor()
        cur.execute(
            """
            INSERT INTO submissions
                (user_id, problem_id, language, code, verdict, status, is_contest)
            VALUES (%s, %s, %s, %s, %s, %s, 1)
            """,
            (session["user_id"], problem_id, language, code, verdict, status)
        )
        mysql.connection.commit()
        cur.close()

        results.append({
            "problem_id": problem_id,
            "title":      sub.get("title", ""),
            "status":     status,
            "verdict":    verdict,
            "passed":     passed_count,
            "total":      total,
            "error":      error_msg,
        })

    # Clear test session
    session.pop("test_problems", None)
    session.pop("test_minutes",  None)
    session.pop("test_started",  None)

    return jsonify({
        "results":     results,
        "total_passed": total_passed,
        "total_problems": len(submissions),
        "time_taken":  time_taken,
    })

@app.route("/logout")
def logout():
    session.clear()
    session.permanent = False
    return redirect(url_for("login"))


@app.route("/testdb")
def testdb():
    cur = mysql.connection.cursor()
    cur.execute("SELECT DATABASE();")
    result = cur.fetchone()
    cur.close()
    return str(result)


if __name__ == "__main__":
    app.run(debug=True)