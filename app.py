import os
import boto3
from flask import Flask, request, flash, redirect, url_for, send_from_directory, render_template, session
from flask_sqlalchemy import SQLAlchemy
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY')
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Use /tmp on AWS EB; local "Uploads" next to this file
app.config['UPLOAD_FOLDER'] = (
    '/tmp/Uploads' if os.getenv('AWS_EB') == 'true'
    else os.path.join(os.path.abspath(os.path.dirname(__file__)), 'Uploads')
)
app.config['S3_BUCKET'] = os.getenv('S3_BUCKET')
app.config['AWS_EB'] = os.getenv('AWS_EB') == 'true'

# ---- NEW (Step 1): ensure upload folder exists at import time ----
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Initialize S3 client (let boto3 use IAM role or env automatically on EB)
s3_client = boto3.client('s3') if app.config['AWS_EB'] else None

db = SQLAlchemy(app)

# -------------------- Models --------------------
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)

class Application(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    job_title = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    resume_file = db.Column(db.String(200), nullable=True)
    job_link = db.Column(db.String(200), nullable=True)
    company = db.Column(db.String(100), nullable=True)
    email_used = db.Column(db.String(100), nullable=True)
    user = db.relationship('User', backref=db.backref('applications', lazy=True))

class Topic(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    user = db.relationship('User', backref=db.backref('topics', lazy=True))

class Subtopic(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey('topic.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=True)
    topic = db.relationship('Topic', backref=db.backref('subtopics', lazy=True))

# ---- NEW (Step 1): DB bootstrap helper, called only when INIT_DB_ON_START="true" ----
def ensure_db_bootstrap():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username='defaultuser').first():
            user = User(username='defaultuser', password=generate_password_hash('defaultpass'))
            db.session.add(user)
            db.session.commit()

if os.getenv("INIT_DB_ON_START") == "true":
    ensure_db_bootstrap()

# -------------------- Routes --------------------
@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    user = db.session.get(User, session['user_id'])
    if not user:
        flash('User not found. Please log in again.', 'error')
        return redirect(url_for('logout'))

    filter_by = request.args.get('filter_by', 'company')
    filter_value = request.args.get('filter_value', '').strip()
    sort_by = request.args.get('sort_by', 'job_title')
    sort_order = request.args.get('sort_order', 'asc')

    query = Application.query.filter_by(user_id=user.id)

    if filter_value:
        if filter_by == 'company':
            query = query.filter(Application.company.ilike(f'%{filter_value}%'))
        elif filter_by == 'email':
            query = query.filter(Application.email_used.ilike(f'%{filter_value}%'))

    if sort_by == 'job_title':
        query = query.order_by(Application.job_title.asc() if sort_order == 'asc' else Application.job_title.desc())
    elif sort_by == 'company':
        query = query.order_by(Application.company.asc() if sort_order == 'asc' else Application.company.desc())

    applications = query.all()
    return render_template('index.html', applications=applications,
                           filter_by=filter_by, filter_value=filter_value,
                           sort_by=sort_by, sort_order=sort_order)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password, password):
            session['user_id'] = user.id
            flash('Login successful!', 'success')
            return redirect(url_for('index'))
        flash('Invalid credentials', 'error')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        if User.query.filter_by(username=username).first():
            flash('Username already exists', 'error')
        else:
            user = User(username=username, password=generate_password_hash(password))
            db.session.add(user)
            db.session.commit()
            flash('Registration successful! Please log in.', 'success')
            return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/logout')
def logout():
    session.pop('user_id', None)
    flash('Logged out successfully', 'success')
    return redirect(url_for('login'))

@app.route('/add', methods=['GET', 'POST'])
def add():
    if 'user_id' not in session:
        flash('Please log in to add an application', 'error')
        return redirect(url_for('login'))
    if request.method == 'POST':
        job_title = request.form['job_title']
        description = request.form['description']
        job_link = request.form['job_link']
        company = request.form['company']
        email = request.form['email']

        file = request.files.get('resume')
        filename = None
        if file and file.filename:
            filename = secure_filename(file.filename)
            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
            if app.config['AWS_EB']:
                try:
                    s3_client.upload_fileobj(file, app.config['S3_BUCKET'], filename)
                except Exception as e:
                    flash(f'Failed to upload resume to S3: {str(e)}', 'error')
                    return redirect(url_for('add'))
            else:
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))

        new_application = Application(
            job_title=job_title,
            description=description,
            resume_file=filename,
            job_link=job_link,
            company=company,
            email_used=email,
            user_id=session['user_id']
        )
        db.session.add(new_application)
        db.session.commit()
        flash('Application added successfully', 'success')
        return redirect(url_for('index'))
    return render_template('add_application.html')

@app.route('/download/<filename>')
def download_file(filename):
    if app.config['AWS_EB']:
        try:
            local_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
            s3_client.download_file(app.config['S3_BUCKET'], filename, local_path)
            return send_from_directory(app.config['UPLOAD_FOLDER'], filename, as_attachment=True)
        except Exception as e:
            flash(f'File not found on S3: {str(e)}', 'error')
            return redirect(url_for('index'))
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename, as_attachment=True)

@app.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    application = db.session.get(Application, id)
    if not application or application.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('index'))
    if request.method == 'POST':
        application.job_title = request.form['job_title']
        application.description = request.form['description']

        resume = request.files.get('resume')
        if resume and resume.filename:
            filename = secure_filename(resume.filename)
            os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
            if app.config['AWS_EB']:
                try:
                    s3_client.upload_fileobj(resume, app.config['S3_BUCKET'], filename)
                    application.resume_file = filename
                except Exception as e:
                    flash(f'Failed to upload resume to S3: {str(e)}', 'error')
                    return redirect(url_for('edit', id=id))
            else:
                resume.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                application.resume_file = filename

        application.job_link = request.form['job_link']
        application.company = request.form['company']
        application.email_used = request.form['email_used']
        db.session.commit()
        flash('Application updated successfully!', 'success')
        return redirect(url_for('index'))
    return render_template('edit.html', application=application)

@app.route('/delete/<int:id>')
def delete(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    application = db.session.get(Application, id)
    if not application or application.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('index'))
    db.session.delete(application)
    db.session.commit()
    flash('Application deleted successfully!', 'success')
    return redirect(url_for('index'))

@app.route('/Uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/learning')
def learning():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    topics = Topic.query.filter_by(user_id=session['user_id']).all()
    return render_template('learning.html', topics=topics)

@app.route('/add_topic', methods=['GET', 'POST'])
def add_topic():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    if request.method == 'POST':
        name = request.form['name']
        topic = Topic(name=name, user_id=session['user_id'])
        db.session.add(topic)
        db.session.commit()
        flash('Topic added successfully!', 'success')
        return redirect(url_for('learning'))
    return render_template('add_topic.html')

@app.route('/edit_topic/<int:id>', methods=['GET', 'POST'])
def edit_topic(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    topic = db.session.get(Topic, id)
    if not topic or topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    if request.method == 'POST':
        topic.name = request.form['name']
        db.session.commit()
        flash('Topic updated successfully!', 'success')
        return redirect(url_for('learning'))
    return render_template('edit_topic.html', topic=topic)

@app.route('/delete_topic/<int:id>')
def delete_topic(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    topic = db.session.get(Topic, id)
    if not topic or topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    db.session.delete(topic)
    db.session.commit()
    flash('Topic deleted successfully!', 'success')
    return redirect(url_for('learning'))

@app.route('/topic/<int:id>')
def topic(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    topic = db.session.get(Topic, id)
    if not topic or topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    return render_template('topic.html', topic=topic)

@app.route('/add_subtopic/<int:topic_id>', methods=['GET', 'POST'])
def add_subtopic(topic_id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    topic = db.session.get(Topic, topic_id)
    if not topic or topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    if request.method == 'POST':
        name = request.form['name']
        description = request.form['description']
        subtopic = Subtopic(name=name, description=description, topic_id=topic_id)
        db.session.add(subtopic)
        db.session.commit()
        flash('Subtopic added successfully!', 'success')
        return redirect(url_for('topic', id=topic_id))
    return render_template('add_subtopic.html', topic=topic)

@app.route('/edit_subtopic/<int:id>', methods=['GET', 'POST'])
def edit_subtopic(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    subtopic = db.session.get(Subtopic, id)
    if not subtopic or subtopic.topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    if request.method == 'POST':
        subtopic.name = request.form['name']
        subtopic.description = request.form['description']
        db.session.commit()
        flash('Subtopic updated successfully!', 'success')
        return redirect(url_for('topic', id=subtopic.topic_id))
    return render_template('edit_subtopic.html', subtopic=subtopic)

@app.route('/delete_subtopic/<int:id>')
def delete_subtopic(id):
    if 'user_id' not in session:
        return redirect(url_for('login'))
    subtopic = db.session.get(Subtopic, id)
    if not subtopic or subtopic.topic.user_id != session['user_id']:
        flash('Unauthorized', 'error')
        return redirect(url_for('learning'))
    topic_id = subtopic.topic_id
    db.session.delete(subtopic)
    db.session.commit()
    flash('Subtopic deleted successfully!', 'success')
    return redirect(url_for('topic', id=topic_id))

@app.route('/debug_routes')
def debug_routes():
    return {'routes': [str(rule) for rule in app.url_map.iter_rules()]}


# --- DEV ONLY runner (keeps production clean) ---
if __name__ == "__main__":
    # for local convenience: create tables + seed default user once
    os.environ.setdefault("INIT_DB_ON_START", "true")
    ensure_db_bootstrap()
    app.run(host="127.0.0.1", port=5000, debug=True)
