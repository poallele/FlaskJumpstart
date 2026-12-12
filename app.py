# Update your imports at the top of app.py
from flask import Flask, render_template, request, redirect, session, Response
from datetime import datetime, timedelta
import re

from flask_sqlalchemy import SQLAlchemy

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from zoneinfo import ZoneInfo

import os

import time
import urllib.request
import urllib.parse
import json


ph = PasswordHasher()
app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///events.db'

app.secret_key = os.environ.get("FLASK_SECRET_KEY", "local-dev-only-key")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_HASH = os.environ.get("ADMIN_PASSWORD_HASH") or ph.hash("local-dev-password")

# Temporary debug line - check your Render "Logs" tab after deploying!
print("DEBUG ENV KEYS:", [k for k in os.environ.keys() if "ADMIN" in k or "FLASK" in k])

db = SQLAlchemy(app)


################################################################################
class Todo(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    eventname    = db.Column(db.String(200), default="")
    room         = db.Column(db.String(200), default="")
    date         = db.Column(db.String(200), default="")
    time         = db.Column(db.String(200), default="")
    comment      = db.Column(db.String(200), default="")
    added_by     = db.Column(db.String(200), default="")
    date_created = db.Column(db.DateTime, default=lambda: datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None))

with app.app_context():
    db.create_all()
    
################################################################################
@app.route('/calendar/all.ics')
def download_all_ics():
    events = Todo.query.order_by(Todo.id).all()
    now_utc = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")

    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//IEEE MC Student Branch//Events Calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH"
    ]

    for event in events:
        start_dt, end_dt, is_all_day = parse_event_datetimes(event.date, event.time)

        if is_all_day:
            dtstart_line = f"DTSTART;VALUE=DATE:{start_dt.strftime('%Y%m%d')}"
            dtend_line = f"DTEND;VALUE=DATE:{end_dt.strftime('%Y%m%d')}"
        else:
            start_utc = start_dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
            end_utc = end_dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
            dtstart_line = f"DTSTART:{start_utc}"
            dtend_line = f"DTEND:{end_utc}"

        summary_text = f"{event.eventname} (IEEE MC)" if event.eventname else "IEEE MC Event"

        ics_lines.extend([
            "BEGIN:VEVENT",
            f"UID:event-{event.id}@ieeemc.org",
            f"DTSTAMP:{now_utc}",
            dtstart_line,
            dtend_line,
            f"SUMMARY:{escape_ics(summary_text)}",
            f"LOCATION:{escape_ics(event.room)}",
            f"DESCRIPTION:{escape_ics(event.comment)}",
            "END:VEVENT"
        ])

    ics_lines.append("END:VCALENDAR")
    ics_content = "\r\n".join(ics_lines) + "\r\n"

    return Response(
        ics_content,
        mimetype="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="IEEE_MC_All_Events.ics"'}
    )
    
################################################################################
def parse_event_datetimes(date_str, time_str):
    """Parses flexible date and time strings into start and end datetime objects."""
    tz = ZoneInfo("America/New_York")
    now = datetime.now(tz)
    
    # 1. Parse Date (handles YYYY-MM-DD, MM/DD/YYYY, MM/DD, Month DD, etc.)
    event_date = now.date()
    date_str = (date_str or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y", "%b %d", "%B %d", "%m/%d"):
        try:
            parsed = datetime.strptime(date_str, fmt)
            if "%Y" not in fmt and "%y" not in fmt:
                parsed = parsed.replace(year=now.year)
            event_date = parsed.date()
            break
        except ValueError:
            continue

    # 2. Parse Time (handles single times like "5:00 PM" or ranges like "5:00 PM - 6:30 PM")
    time_str = (time_str or "").strip()
    parts = re.split(r'\s*[-–to]+\s*', time_str, maxsplit=1)
    
    def parse_single_time(t_str):
        t_str = t_str.strip().upper().replace(".", "")
        for fmt in ("%I:%M %p", "%I:%M%p", "%I %p", "%I%p", "%H:%M"):
            try:
                return datetime.strptime(t_str, fmt).time()
            except ValueError:
                continue
        return None

    start_time = parse_single_time(parts[0]) if parts else None
    end_time = parse_single_time(parts[1]) if len(parts) > 1 else None

    if start_time:
        start_dt = datetime.combine(event_date, start_time, tzinfo=tz)
        end_dt = datetime.combine(event_date, end_time, tzinfo=tz) if end_time else start_dt + timedelta(hours=1)
        if end_dt <= start_dt:
            end_dt += timedelta(days=1)
        return start_dt, end_dt, False
    else:
        # Fallback to an all-day event if time isn't recognizable
        start_dt = datetime.combine(event_date, datetime.min.time(), tzinfo=tz)
        return start_dt, start_dt + timedelta(days=1), True

def escape_ics(text):
    """Escapes special characters required by the RFC 5545 iCalendar spec."""
    if not text:
        return ""
    return str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

@app.route('/calendar/<int:id>.ics')
def download_ics(id):
    event = Todo.query.get_or_404(id)
    start_dt, end_dt, is_all_day = parse_event_datetimes(event.date, event.time)
    
    # Convert timestamps to UTC for universal calendar compatibility
    now_utc = datetime.now(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    
    if is_all_day:
        dtstart_line = f"DTSTART;VALUE=DATE:{start_dt.strftime('%Y%m%d')}"
        dtend_line = f"DTEND;VALUE=DATE:{end_dt.strftime('%Y%m%d')}"
    else:
        start_utc = start_dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
        end_utc = end_dt.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
        dtstart_line = f"DTSTART:{start_utc}"
        dtend_line = f"DTEND:{end_utc}"

    ics_lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//IEEE MC Student Branch//Events Calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:event-{event.id}@ieeemc.org",
        f"DTSTAMP:{now_utc}",
        dtstart_line,
        dtend_line,
        f"SUMMARY:{escape_ics(event.eventname + ' (IEEE MC)' or 'IEEE MC Event')}",
        f"LOCATION:{escape_ics(event.room)}",
        f"DESCRIPTION:{escape_ics(event.comment)}",
        "END:VEVENT",
        "END:VCALENDAR"
    ]
    
    # iCalendar spec requires CRLF (\r\n) line endings
    ics_content = "\r\n".join(ics_lines) + "\r\n"
    
    # Create a clean filename
    safe_name = re.sub(r'[^a-zA-Z0-9_-]', '_', event.eventname or 'event').strip('_')
    filename = f"{safe_name or 'event'}_{event.id}.ics"

    return Response(
        ics_content,
        mimetype="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )
    
################################################################################
_cached_update = {"text": "Unavailable", "expires": 0}

def get_last_updated():
    now = time.time()
    if now < _cached_update["expires"]:
        return _cached_update["text"]

    try:
        
        host = ".".join(["api", "github", "com"])
        path = "/".join(["", "repos", "poallele", "FlaskJumpstart", "commits"])
        url = urllib.parse.urlunparse(("https", host, path, "", "per_page=1", ""))
        
        req = urllib.request.Request(url, headers={"User-Agent": "FlaskApp"})
        with urllib.request.urlopen(req, timeout=5) as res:
            data = json.loads(res.read().decode())
            raw_date = data.pop(0)["commit"]["committer"]["date"]
            dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
            _cached_update["text"] = dt.strftime("%b %d, %Y %I:%M %p EST")
            _cached_update["expires"] = now + 600
    
    except Exception as e:
        _cached_update["text"] = f"Unavailable ({e})"
        _cached_update["expires"] = now + 60

    return _cached_update["text"]

################################################################################
@app.route('/login/', methods=['POST', 'GET'])
def login():
    if request.method == 'POST':
        if not ADMIN_HASH:
            return "Server error: ADMIN_PASSWORD_HASH is not set."

        username = request.form.get('username', '')
        password = request.form.get('password', '')

        if username == ADMIN_USERNAME:
            try:
                if ph.verify(ADMIN_HASH.strip(), password):
                    session['admin'] = True
                    return redirect('/')
            except VerifyMismatchError:
                pass

        return 'Invalid login.'

    return render_template('login.html')



################################################################################
@app.route('/logout/')
def logout():
    session.pop('admin', None)
    return redirect('/')


################################################################################################################################################################
@app.route('/', methods=['POST', 'GET'])
def add():
    if request.method == 'POST':
        if not session.get('admin'):
            return redirect('/login/')

        new_event = Todo(
            eventname=request.form.get('eventname', ''),
            room=request.form.get('room', '') + ", 51 Mannakee Street, Rockville, MD 20850",
            date=request.form.get('date', ''),
            time=request.form.get('time', ''),
            comment=request.form.get('comment', ''),
            added_by=request.form.get('added_by', '')
        )

        try:
            db.session.add(new_event)
            db.session.commit()
            return redirect('/')
        except Exception as e:
            db.session.rollback()
            return f'There was an issue adding your event: {e}'

    else:
        eventsList = Todo.query.order_by(Todo.id).all()
        return render_template('index.html', eventsList=eventsList, last_updated=get_last_updated())

################################################################################
@app.route('/delete/<int:id>')
def delete(id):
    if not session.get('admin'):
        return redirect('/login/')

    event = Todo.query.get_or_404(id)

    try:
        db.session.delete(event)
        db.session.commit()
        return redirect('/')
    except Exception as e:
        return f'There was an issue removing your event: {e}'

################################################################################
@app.route('/modify/<int:id>', methods=['GET', 'POST'])
def modify(id):
    if not session.get('admin'):
        return redirect('/login/')

    event = Todo.query.get_or_404(id)

    if request.method == 'POST':
        event.eventname = request.form['eventname']
        event.room      = request.form['room']
        event.date      = request.form['date']
        event.time      = request.form['time']
        event.comment   = request.form['comment']

        try:
            db.session.commit()
            return redirect('/')
        except Exception as e:
            return f'There was an issue modifying your event: {e}'
    else:
        return render_template('modify.html', event=event)
    
################################################################################
@app.route('/clone/<int:id>')
def clone(id):
    if not session.get('admin'):
        return redirect('/login/')

    event = Todo.query.get_or_404(id)

    cloned_event = Todo(
        eventname=event.eventname,
        room=event.room,
        date=event.date,
        time=event.time,
        comment=event.comment,
        added_by=event.added_by
    )

    try:
        db.session.add(cloned_event)
        db.session.commit()
        return redirect('/')
    except Exception as e:
        db.session.rollback()
        return f'There was an issue cloning your event: {e}'

################################################################################
@app.route('/metadata/<int:id>', methods=['GET', 'POST'])
def metadata(id):
    event = Todo.query.get_or_404(id)

    if request.method == 'POST':
        if not session.get('admin'):
            return redirect('/login/')

        event.eventname = request.form.get('eventname', '')
        event.room      = request.form.get('room', '')
        event.date      = request.form.get('date', '')
        event.time      = request.form.get('time', '')
        event.comment   = request.form.get('comment', '')
        event.added_by  = request.form.get('added_by', '')

        try:
            db.session.commit()
            return redirect('/')
        except Exception as e:
            db.session.rollback()
            return f'There was an issue updating the metadata of your event: {e}'
    else:
        return render_template('metadata.html', event=event)
    
################################################################################
@app.route('/up/<int:id>', methods=['GET', 'POST'])
def up(id):
    if not session.get('admin'):
        return redirect('/login/')

    event = Todo.query.get_or_404(id)
    other = Todo.query.filter(Todo.id < id).order_by(Todo.id.desc()).first()

    if not other:
        return redirect('/')

    try:
        target_id = other.id
        event.id = -1
        db.session.commit()
        other.id = id
        db.session.commit()
        event.id = target_id
        db.session.commit()
        return redirect('/')
    except Exception as e:
        db.session.rollback()
        return f'There was an issue moving your event up: {e}'
    
################################################################################
@app.route('/down/<int:id>', methods=['GET', 'POST'])
def down(id):
    if not session.get('admin'):
        return redirect('/login/')

    event = Todo.query.get_or_404(id)
    other = Todo.query.filter(Todo.id > id).order_by(Todo.id.asc()).first()

    if not other:
        return redirect('/')

    try:
        target_id = other.id
        event.id = -1
        db.session.commit()
        other.id = id
        db.session.commit()
        event.id = target_id
        db.session.commit()
        return redirect('/')
    except Exception as e:
        db.session.rollback()
        return f'There was an issue moving your event down: {e}'

################################################################################
if __name__ == "__main__":
    app.run(debug=True)
    
    #python -m pip freeze > requirements.txt
    #python -c "import secrets; from argon2 import PasswordHasher; print('FLASK_SECRET_KEY:', secrets.token_hex(32)); print('ADMIN_PASSWORD_HASH:', PasswordHasher().hash('PUT_YOUR_REAL_PASSWORD_HERE'))"