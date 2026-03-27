import os
import uuid
from datetime import datetime
from functools import wraps

from flask import (Flask, render_template, redirect, url_for, flash,
                   request, abort, jsonify)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (LoginManager, UserMixin, login_user, logout_user,
                         login_required, current_user)
from flask_mail import Mail, Message
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, IntegerField, TextAreaField, EmailField
from wtforms.validators import DataRequired, Email, Length, NumberRange, EqualTo
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-change-in-prod')
app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get('DATABASE_URL', 'sqlite:///revisio.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Mail config (optional – graceful if not set)
app.config['MAIL_SERVER'] = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.environ.get('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = True
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = os.environ.get('MAIL_DEFAULT_SENDER', 'noreply@revisio.app')

db = SQLAlchemy(app)
mail = Mail(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message_category = 'info'

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    projects = db.relationship('Project', backref='designer', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    name = db.Column(db.String(200), nullable=False)
    client_name = db.Column(db.String(120), nullable=False)
    client_email = db.Column(db.String(120), nullable=False)
    description = db.Column(db.Text)
    revision_limit = db.Column(db.Integer, nullable=False, default=3)
    extra_revision_price = db.Column(db.Float, default=150.0)
    status = db.Column(db.String(20), default='active')  # active, complete, archived
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    revisions = db.relationship('Revision', backref='project', lazy=True,
                                order_by='Revision.created_at')

    @property
    def revision_count(self):
        return len([r for r in self.revisions if r.status != 'withdrawn'])

    @property
    def revisions_remaining(self):
        return max(0, self.revision_limit - self.revision_count)

    @property
    def is_limit_reached(self):
        return self.revision_count >= self.revision_limit

    @property
    def client_url(self):
        return url_for('client_portal', token=self.token, _external=True)


class Revision(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id'), nullable=False)
    round_number = db.Column(db.Integer, nullable=False)
    feedback = db.Column(db.Text, nullable=False)
    client_name = db.Column(db.String(120))
    is_extra = db.Column(db.Boolean, default=False)  # paid extra revision
    status = db.Column(db.String(20), default='pending')  # pending, in_progress, complete, withdrawn
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class WaitlistEntry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    name = db.Column(db.String(120))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

class RegisterForm(FlaskForm):
    name = StringField('Full Name', validators=[DataRequired(), Length(2, 120)])
    email = EmailField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired(), Length(8)])
    confirm = PasswordField('Confirm Password', validators=[DataRequired(), EqualTo('password')])


class LoginForm(FlaskForm):
    email = EmailField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])


class ProjectForm(FlaskForm):
    name = StringField('Project Name', validators=[DataRequired(), Length(2, 200)])
    client_name = StringField('Client Name', validators=[DataRequired(), Length(2, 120)])
    client_email = EmailField('Client Email', validators=[DataRequired(), Email()])
    description = TextAreaField('Project Description')
    revision_limit = IntegerField('Number of Revisions Included',
                                  validators=[DataRequired(), NumberRange(1, 20)],
                                  default=3)
    extra_revision_price = IntegerField('Price per Extra Revision ($)',
                                        validators=[NumberRange(0, 10000)],
                                        default=150)


class RevisionForm(FlaskForm):
    feedback = TextAreaField('Your Feedback / Revision Request',
                             validators=[DataRequired(), Length(10, 5000)])


class WaitlistForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired()])
    email = EmailField('Email', validators=[DataRequired(), Email()])

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def send_email(subject, recipients, body_html, body_text=''):
    if not app.config.get('MAIL_USERNAME'):
        return  # Email not configured, skip silently
    try:
        msg = Message(subject, recipients=recipients,
                      html=body_html, body=body_text)
        mail.send(msg)
    except Exception as e:
        app.logger.error(f"Email failed: {e}")


def notify_designer_new_revision(project, revision):
    designer = project.designer
    body = f"""
    <h2>New revision request on "{project.name}"</h2>
    <p><strong>From:</strong> {project.client_name}</p>
    <p><strong>Round:</strong> #{revision.round_number}</p>
    <p><strong>Feedback:</strong><br>{revision.feedback}</p>
    <p>Revisions used: {project.revision_count} / {project.revision_limit}</p>
    <p><a href="{url_for('project_detail', project_id=project.id, _external=True)}">View project →</a></p>
    """
    send_email(
        f'[Revisio] New revision request – {project.name}',
        [designer.email],
        body
    )


def notify_designer_limit_reached(project):
    designer = project.designer
    body = f"""
    <h2>Revision limit reached on "{project.name}"</h2>
    <p>Your client <strong>{project.client_name}</strong> has used all {project.revision_limit} included revisions.</p>
    <p>Any further requests will be flagged as extra (${project.extra_revision_price:.0f} each).</p>
    <p><a href="{url_for('project_detail', project_id=project.id, _external=True)}">View project →</a></p>
    """
    send_email(
        f'[Revisio] Revision limit reached – {project.name}',
        [designer.email],
        body
    )

# ---------------------------------------------------------------------------
# Routes – Public / Landing
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    form = WaitlistForm()
    return render_template('index.html', form=form)


@app.route('/waitlist', methods=['POST'])
def waitlist():
    form = WaitlistForm()
    if form.validate_on_submit():
        existing = WaitlistEntry.query.filter_by(email=form.email.data).first()
        if not existing:
            entry = WaitlistEntry(email=form.email.data, name=form.name.data)
            db.session.add(entry)
            db.session.commit()
        flash("You're on the list! We'll be in touch soon.", 'success')
    return redirect(url_for('index') + '#waitlist')


# ---------------------------------------------------------------------------
# Routes – Auth
# ---------------------------------------------------------------------------

@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    form = RegisterForm()
    if form.validate_on_submit():
        if User.query.filter_by(email=form.email.data).first():
            flash('That email is already registered.', 'danger')
            return render_template('register.html', form=form)
        user = User(name=form.name.data, email=form.email.data)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        flash(f'Welcome, {user.name}! Create your first project below.', 'success')
        return redirect(url_for('dashboard'))
    return render_template('register.html', form=form)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and user.check_password(form.password.data):
            login_user(user, remember=True)
            next_page = request.args.get('next')
            return redirect(next_page or url_for('dashboard'))
        flash('Incorrect email or password.', 'danger')
    return render_template('login.html', form=form)


@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

# ---------------------------------------------------------------------------
# Routes – Designer Dashboard
# ---------------------------------------------------------------------------

@app.route('/dashboard')
@login_required
def dashboard():
    projects = Project.query.filter_by(user_id=current_user.id)\
                            .order_by(Project.created_at.desc()).all()
    return render_template('dashboard.html', projects=projects)


@app.route('/projects/new', methods=['GET', 'POST'])
@login_required
def new_project():
    form = ProjectForm()
    if form.validate_on_submit():
        project = Project(
            name=form.name.data,
            client_name=form.client_name.data,
            client_email=form.client_email.data,
            description=form.description.data,
            revision_limit=form.revision_limit.data,
            extra_revision_price=form.extra_revision_price.data,
            user_id=current_user.id,
        )
        db.session.add(project)
        db.session.commit()
        flash('Project created! Share the client link below.', 'success')
        return redirect(url_for('project_detail', project_id=project.id))
    return render_template('new_project.html', form=form)


@app.route('/projects/<int:project_id>')
@login_required
def project_detail(project_id):
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    return render_template('project_detail.html', project=project)


@app.route('/projects/<int:project_id>/status', methods=['POST'])
@login_required
def update_revision_status(project_id):
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    revision_id = request.form.get('revision_id', type=int)
    new_status = request.form.get('status')
    allowed = ['pending', 'in_progress', 'complete']
    if new_status not in allowed:
        abort(400)
    revision = Revision.query.filter_by(id=revision_id, project_id=project.id).first_or_404()
    revision.status = new_status
    db.session.commit()
    flash('Revision status updated.', 'success')
    return redirect(url_for('project_detail', project_id=project.id))


@app.route('/projects/<int:project_id>/mark-complete', methods=['POST'])
@login_required
def mark_project_complete(project_id):
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    project.status = 'complete'
    db.session.commit()
    flash('Project marked as complete.', 'success')
    return redirect(url_for('project_detail', project_id=project.id))

# ---------------------------------------------------------------------------
# Routes – Client Portal
# ---------------------------------------------------------------------------

@app.route('/c/<token>')
def client_portal(token):
    project = Project.query.filter_by(token=token).first_or_404()
    form = RevisionForm()
    return render_template('client_portal.html', project=project, form=form)


@app.route('/c/<token>/submit', methods=['POST'])
def submit_revision(token):
    project = Project.query.filter_by(token=token).first_or_404()

    if project.status == 'complete':
        flash('This project has been marked complete. No further revisions can be submitted.', 'warning')
        return redirect(url_for('client_portal', token=token))

    form = RevisionForm()
    if form.validate_on_submit():
        is_extra = project.is_limit_reached
        round_num = project.revision_count + 1
        revision = Revision(
            project_id=project.id,
            round_number=round_num,
            feedback=form.feedback.data,
            client_name=project.client_name,
            is_extra=is_extra,
        )
        db.session.add(revision)
        db.session.commit()

        # Notify designer
        notify_designer_new_revision(project, revision)

        # Check if limit just hit
        if project.revision_count == project.revision_limit:
            notify_designer_limit_reached(project)

        if is_extra:
            flash(f'Your extra revision request has been submitted. '
                  f'Note: extra revisions are billed at ${project.extra_revision_price:.0f} each.', 'warning')
        else:
            flash(f'Revision #{round_num} submitted! Your designer has been notified.', 'success')

    return redirect(url_for('client_portal', token=token))

# ---------------------------------------------------------------------------
# API – simple JSON for status badge (embeddable later)
# ---------------------------------------------------------------------------

@app.route('/api/project/<token>/status')
def api_project_status(token):
    project = Project.query.filter_by(token=token).first_or_404()
    return jsonify({
        'project': project.name,
        'revision_limit': project.revision_limit,
        'revisions_used': project.revision_count,
        'revisions_remaining': project.revisions_remaining,
        'limit_reached': project.is_limit_reached,
    })

# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------

with app.app_context():
    db.create_all()

if __name__ == '__main__':
    app.run(debug=True)
