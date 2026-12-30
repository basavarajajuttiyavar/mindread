import asyncio
import base64
import csv
import io
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import bcrypt
import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from jose import JWTError, jwt
from pydantic import BaseModel

from db import db
import question_pdfs as qp

load_dotenv(dotenv_path=Path(__file__).parent.parent / '.env')

app = FastAPI()

_FRONTEND = os.environ.get('FRONTEND_URL', 'http://localhost:5173')
app.add_middleware(
    CORSMiddleware,
    allow_origins=[_FRONTEND],
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={'error': exc.detail})

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={'error': str(exc)})

JWT_SECRET = os.environ.get('JWT_SECRET', 'mindcheck_secret_key')
ALGO = 'HS256'

# ── Shared response schemas ───────────────────────────────────────────────────

_R400  = {400: {'description': 'Bad request'}}
_R401  = {401: {'description': 'Unauthorized — missing or invalid token'}}
_R403  = {403: {'description': 'Forbidden — admin access required'}}
_R404  = {404: {'description': 'Not found'}}
_R500  = {500: {'description': 'Server error'}}
_RAUTH = {**_R401, **_R403}

# ── Auth helpers ──────────────────────────────────────────────────────────────

def make_token(payload: dict) -> str:
    data = {**payload, 'exp': datetime.now(timezone.utc) + timedelta(days=7)}
    return jwt.encode(data, JWT_SECRET, algorithm=ALGO)


def get_current_user(request: Request) -> dict:
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        raise HTTPException(status_code=401, detail='No token')
    try:
        return jwt.decode(auth[7:], JWT_SECRET, algorithms=[ALGO])
    except JWTError:
        raise HTTPException(status_code=401, detail='Invalid token')


def get_admin(request: Request) -> dict:
    user = get_current_user(request)
    if user.get('role') != 'admin':
        raise HTTPException(status_code=403, detail='Forbidden')
    return user


# ── OTP / Email ───────────────────────────────────────────────────────────────

def make_otp() -> str:
    return str(100000 + secrets.randbelow(900000))


_brevo_key    = os.environ.get('BREVO_API_KEY', '')
_brevo_sender = os.environ.get('BREVO_SENDER', '')
_email_configured = bool(_brevo_key and _brevo_sender)


def send_otp(email: str, otp: str):
    if not _email_configured:
        print(f'[DEV] OTP for {email}: {otp}', flush=True)
        return
    try:
        import httpx
        resp = httpx.post(
            'https://api.brevo.com/v3/smtp/email',
            headers={'api-key': _brevo_key, 'Content-Type': 'application/json'},
            json={
                'sender':  {'name': 'MindCheck', 'email': _brevo_sender},
                'to':      [{'email': email}],
                'subject': 'MindCheck — Your verification code',
                'htmlContent': f'''
                  <div style="font-family:sans-serif;max-width:480px;margin:auto;padding:32px;
                              border:1px solid #e5e7eb;border-radius:12px;">
                    <h2 style="color:#1d4ed8;">MindCheck</h2>
                    <p style="color:#374151;">Your one-time verification code is:</p>
                    <div style="font-size:36px;font-weight:700;letter-spacing:10px;
                                color:#1d4ed8;padding:16px 0;">{otp}</div>
                    <p style="color:#6b7280;font-size:14px;">
                      Expires in <strong>15 minutes</strong>. Do not share it with anyone.
                    </p>
                  </div>''',
            },
            timeout=10,
        )
        resp.raise_for_status()
        print(f'[mailer] OTP sent OK to {email}', flush=True)
    except Exception as exc:
        print(f'[mailer] FAILED to send OTP to {email}: {exc}', flush=True)


def send_password_reset_email(email: str, otp: str):
    if not _email_configured:
        print(f'[DEV] Password reset code for {email}: {otp}', flush=True)
        return
    try:
        import httpx
        resp = httpx.post(
            'https://api.brevo.com/v3/smtp/email',
            headers={'api-key': _brevo_key, 'Content-Type': 'application/json'},
            json={
                'sender':  {'name': 'MindCheck', 'email': _brevo_sender},
                'to':      [{'email': email}],
                'subject': 'MindCheck — Reset your password',
                'htmlContent': f'''
                  <div style="font-family:sans-serif;max-width:480px;margin:auto;padding:32px;
                              border:1px solid #e5e7eb;border-radius:12px;">
                    <h2 style="color:#1d4ed8;">MindCheck</h2>
                    <p style="color:#374151;">We received a request to reset your password. Use the code below:</p>
                    <div style="font-size:36px;font-weight:700;letter-spacing:10px;
                                color:#1d4ed8;padding:16px 0;">{otp}</div>
                    <p style="color:#6b7280;font-size:14px;">
                      Expires in <strong>15 minutes</strong>. If you did not request this, you can safely ignore this email —
                      your password will not be changed.
                    </p>
                  </div>''',
            },
            timeout=10,
        )
        resp.raise_for_status()
        print(f'[mailer] Password reset email sent OK to {email}', flush=True)
    except Exception as exc:
        print(f'[mailer] FAILED to send password reset email to {email}: {exc}', flush=True)


# ── AI-generated write-up (Gemini primary, Groq fallback) ────────────────────
# Writes the short note shown as "AI Assessment" in the admin panel, meant to be
# pasted straight into what the admin sends the user alongside the PDF-rubric
# result — so it must be short, direct, and never contradict the label/action
# that was already computed deterministically (src/data/questions.js). It only
# explains *why* that already-decided result fits this student's specific
# answers; it never re-derives or second-guesses the classification itself.
#
# Career-fit categories (counselling-10th/12th) use a completely different
# rubric — "dominant interest area", not Healthy/Moderate/High distress — so
# they get their own prompt. Using the mental-health prompt for a career-fit
# submission previously made the AI invent its own competing classification
# that contradicted the PDF's actual stream/degree recommendation.
#
# Gemini is tried first (GEMINI_API_KEY); if it's unset, errors, or comes back
# empty, we fall back to Groq (GROQ_API_KEY) so the write-up never silently goes
# missing the way it did when the old Gemini key got revoked (it was committed
# in plaintext in DEMO.md — Google's public-repo leak scanner killed it; that had
# nothing to do with running out of a quota/credit balance).

_CAREER_FIT_CATEGORIES = ('counselling-10th', 'counselling-12th')

async def _call_gemini_analysis(system_prompt: str, user_prompt: str, max_tokens: int = 400) -> str:
    api_key = os.environ.get('GEMINI_API_KEY', '')
    if not api_key:
        raise ValueError('GEMINI_API_KEY not set')

    # 'gemini-flash-lite-latest' is a rolling alias Google repoints at whatever their
    # current lite-flash model is — pinned versions (e.g. gemini-2.5-flash) get retired
    # every few months and start 404ing, which is what happened to the very first key.
    model = os.environ.get('GEMINI_MODEL', 'gemini-flash-lite-latest')
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
            headers={'x-goog-api-key': api_key},
            json={
                'system_instruction': {'parts': [{'text': system_prompt}]},
                'contents': [{'role': 'user', 'parts': [{'text': user_prompt}]}],
                'generationConfig': {'maxOutputTokens': max_tokens, 'temperature': 0.6},
            },
        )
        resp.raise_for_status()

    text = (resp.json()
            .get('candidates', [{}])[0]
            .get('content', {})
            .get('parts', [{}])[0]
            .get('text', ''))
    if not text:
        raise ValueError('Empty response from Gemini')
    return text


async def _call_groq_analysis(system_prompt: str, user_prompt: str, max_tokens: int = 600) -> str:
    api_key = os.environ.get('GROQ_API_KEY', '')
    if not api_key:
        raise ValueError('GROQ_API_KEY not set')

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            'https://api.groq.com/openai/v1/chat/completions',
            headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
            json={
                'model': os.environ.get('GROQ_ANALYSIS_MODEL', 'openai/gpt-oss-120b'),
                'messages': [
                    {'role': 'system', 'content': system_prompt},
                    {'role': 'user', 'content': user_prompt},
                ],
                'max_tokens': max_tokens,
                'temperature': 0.6,
                'reasoning_effort': 'low',
            },
        )
        resp.raise_for_status()

    text = resp.json()['choices'][0]['message']['content'].strip()
    if not text:
        raise ValueError('Empty response from Groq')
    return text


def _build_answers_text(answers: dict, questions: list) -> str:
    label_map = {'A': 'Rarely or Never', 'B': 'Sometimes', 'C': 'Often', 'D': 'Almost Always'}

    def get_answer(q):
        return answers.get(str(q['id']), answers.get(q['id'], '?'))

    return '\n'.join(
        f'Q{q["id"]} [{q["part"]}]: "{q["text"]}" -> {get_answer(q)} ({label_map.get(get_answer(q), "?")})'
        for q in questions
    )


async def generate_analysis(category: str, category_label: str, label: str, action: str,
                             answers: dict, questions: list) -> str:
    answers_text = _build_answers_text(answers, questions)

    if category in _CAREER_FIT_CATEGORIES:
        system_prompt = (
            'You write a short internal note for a career counsellor to paste directly to a student, '
            'right below their already-decided result — so it must be brief and ready to send as-is, '
            'not something the counsellor has to edit down first.\n\n'
            'A separate rubric has ALREADY assigned this student a career-interest profile. Do not '
            're-derive it, question it, or suggest a different stream/profile — your only job is to '
            'point to 2-3 concrete answers that explain why it fits.\n\n'
            'Rules: one paragraph, 40-60 words, plain direct sentences, second person, no preamble '
            '("Looking at your answers..." / "Thank you for..."), no bullet points, no restating the '
            'profile name in full (the counsellor already has that).'
        )
        user_prompt = (
            f'Category: {category_label}\n'
            f'Assigned profile (fixed, do not change): {label}\n'
            f'Official recommendation already given: {action}\n\n'
            f'Answers:\n{answers_text}\n\n'
            f'Write the 40-60 word note now.'
        )
    else:
        safety_flag = any(
            (q.get('safetyQuestion') or q.get('safety_question'))
            and str(answers.get(str(q['id']), answers.get(q['id'], ''))) in ('C', 'D')
            for q in questions
        )
        system_prompt = (
            'You write a short internal note for a counsellor to paste directly to a student, right '
            'below their already-decided result — so it must be brief and ready to send as-is, not '
            'something the counsellor has to edit down first.\n\n'
            'A separate rubric has ALREADY classified this student\'s result. Do not re-derive, '
            'question, or restate that classification — your only job is to point out 2-3 concrete '
            'patterns from their specific answers and give ONE specific next step.\n\n'
            'Rules: max 2 short sentences per idea, 70-100 words total, plain direct language, second '
            'person, no preamble ("Thank you for sharing..." / "Looking over your responses..."), no '
            'bullet points, no generic filler like "seek help if needed" — be concrete. The next step '
            'must be something the student can act on themselves (e.g. "talk to your school counsellor", '
            '"tell a trusted adult today", "call a crisis line") — never invent a specific resource, '
            'booking link, appointment, or offer ("schedule with me", "the link below") that does not '
            'actually exist.'
            + (
                '\n\nSAFETY: a safety question was answered C or D. Open with one direct, urgent '
                'sentence naming that and recommending immediate professional contact, before anything else.'
                if safety_flag else ''
            )
        )
        user_prompt = (
            f'Category: {category_label}\n'
            f'Classification (fixed, do not change): {label}\n\n'
            f'Answers:\n{answers_text}\n\n'
            f'Write the note now (70-100 words).'
        )

    try:
        return await _call_gemini_analysis(system_prompt, user_prompt)
    except Exception as exc:
        print(f'Gemini analysis failed, falling back to Groq: {exc}', flush=True)
        return await _call_groq_analysis(system_prompt, user_prompt)


async def _store_analysis(submission_id: int, category: str, category_label: str, label: str,
                           action: str, answers: dict, questions: list):
    try:
        analysis = await generate_analysis(category, category_label, label, action, answers, questions)
        with db() as cur:
            cur.execute('UPDATE submissions SET ai_analysis = %s WHERE id = %s', (analysis, submission_id))
    except Exception as exc:
        print(f'AI analysis background error: {exc}', flush=True)


# ── On-demand Kannada translation (Gemini primary, Groq fallback) ────────────
# Powers the "ಕನ್ನಡ" toggle on a user's released result (admin's free-typed
# answer/note, plus any career profile text) — unlike the question bank, this
# text is written per-submission by an admin, so it can't be pre-translated;
# it's translated live, on demand, the first time a user taps the toggle.

_TRANSLATE_SYSTEM_PROMPT = (
    'You are a professional English-to-Kannada translator for a mental wellness / career '
    'counselling platform. Translate the given text into natural, plain Kannada that a general '
    'reader can understand. Preserve the meaning exactly — do not add, remove, soften, or '
    'reinterpret any information, and keep the same tone and level of seriousness. '
    'Output ONLY the Kannada translation and nothing else — no English, no explanations, no quotes.'
)


async def _translate_one_kn(text: str) -> str:
    if not text or not text.strip():
        return text
    try:
        return (await _call_gemini_analysis(_TRANSLATE_SYSTEM_PROMPT, text)).strip()
    except Exception as exc:
        print(f'Gemini translate failed, falling back to Groq: {exc}', flush=True)
        return (await _call_groq_analysis(_TRANSLATE_SYSTEM_PROMPT, text)).strip()


class TranslateBody(BaseModel):
    texts: list[str]


@app.post('/api/translate', responses=_R401)
async def translate_kannada(body: TranslateBody, request: Request):
    get_current_user(request)
    if len(body.texts) > 10:
        raise HTTPException(400, 'Too many texts in one request.')
    try:
        translations = await asyncio.gather(*[_translate_one_kn(t) for t in body.texts])
    except Exception as exc:
        print(f'[translate] failed: {exc}', flush=True)
        raise HTTPException(502, 'Translation is temporarily unavailable. Please try again later.')
    return {'ok': True, 'translations': list(translations)}


# ── AI sanity-check (Groq free tier) ─────────────────────────────────────────
# This does NOT re-grade or override the deterministic point-rubric score computed
# on the frontend (src/data/questions.js) — it's a second pair of eyes that flags
# anything arithmetically or logically inconsistent (e.g. a score outside the valid
# range, or a Healthy/Distress label that doesn't match the answer pattern) so an
# admin can double-check before releasing a result. Requires GROQ_API_KEY (free at
# console.groq.com); silently skipped if unset. Default model is an open-weight
# reasoning model Groq currently hosts on its free tier — override with GROQ_MODEL
# if Groq's free-tier lineup changes (check `GET /openai/v1/models` for your key).

_GROQ_MODEL = os.environ.get('GROQ_MODEL', 'openai/gpt-oss-20b')


async def check_score_sanity(category: str, category_label: str, answers: dict,
                              score: int, total: int, level: str, label: str) -> str:
    api_key = os.environ.get('GROQ_API_KEY', '')
    if not api_key:
        return ''

    counts = {'A': 0, 'B': 0, 'C': 0, 'D': 0}
    for a in answers.values():
        if a in counts:
            counts[a] += 1
    min_score, max_score = total * 1, total * 4
    is_career_fit = category in _CAREER_FIT_CATEGORIES

    system_prompt = (
        'You are a strict QA checker for a scored questionnaire. You do not grade — a separate '
        'scoring engine already computed the result deterministically. You only verify it looks '
        'internally consistent.\n\n'
        'Rubric: each answered question is worth 1 (A) to 4 (D) points. total = number of '
        'questions answered. A valid score always falls within [total*1, total*4] inclusive.\n\n'
        + ('This is a career-fit assessment — it uses a different "dominant interest area" rubric, '
           'not a Healthy/Distress scale. Only flag it if the score is outside the valid range. '
           'Never flag it based on the label text.\n\n'
           if is_career_fit else
           'This is a mental-health assessment. Label should be "Healthy Coping" when at least 60% '
           'of answers are A/B, "High Distress" when at least 60% are C/D, otherwise "Moderate '
           'Stress". Flag it if the score is outside the valid range, OR if the label clearly '
           'contradicts the answer counts.\n\n')
        + 'Reply with exactly the word OK if everything is consistent. Otherwise reply with one '
          'short sentence (under 20 words) describing what looks wrong. Never say anything else.'
    )
    user_prompt = (
        f'Category: {category_label}\n'
        f'Answer counts: A={counts["A"]} B={counts["B"]} C={counts["C"]} D={counts["D"]}\n'
        f'Computed score: {score} (valid range {min_score}-{max_score})\n'
        f'Computed label: {label} (level={level})'
    )

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                'https://api.groq.com/openai/v1/chat/completions',
                headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
                json={
                    'model': _GROQ_MODEL,
                    'messages': [
                        {'role': 'system', 'content': system_prompt},
                        {'role': 'user', 'content': user_prompt},
                    ],
                    'max_tokens': 300,
                    'temperature': 0,
                    'reasoning_effort': 'low',
                },
            )
        resp.raise_for_status()
        text = resp.json()['choices'][0]['message']['content'].strip()
        return text or 'OK'
    except Exception as exc:
        print(f'Groq sanity-check error: {exc}', flush=True)
        return ''


async def _store_score_check(submission_id: int, category: str, category_label: str, answers: dict,
                              score: int, total: int, level: str, label: str):
    check = await check_score_sanity(category, category_label, answers, score, total, level, label)
    if not check:
        return
    with db() as cur:
        cur.execute('UPDATE submissions SET score_check = %s WHERE id = %s', (check, submission_id))


# ── Pydantic request models ───────────────────────────────────────────────────

class RegisterBody(BaseModel):
    name: str
    email: str
    password: str
    category: Optional[str] = None
    institution: Optional[str] = None
    captchaToken: Optional[str] = None
    service: str = 'mindcheck'
    grade: Optional[str] = None

class VerifyOtpBody(BaseModel):
    email: str
    otp: str

class ResendOtpBody(BaseModel):
    email: str

class LoginBody(BaseModel):
    email: str
    password: str

class ForgotPasswordBody(BaseModel):
    email: str

class ResetPasswordBody(BaseModel):
    email: str
    otp: str
    newPassword: str

class SubmitBody(BaseModel):
    category: str
    categoryLabel: Optional[str] = None
    answers: dict
    questions: Optional[list] = None
    score: int
    total: int
    level: str
    label: str
    action: str
    safety_flag: bool = False
    section: Optional[str] = None

class ReleaseBody(BaseModel):
    adminNotes: Optional[str] = None
    action: Optional[str] = None
    adminAction: Optional[str] = None

class QuestionBody(BaseModel):
    category_id: Optional[str] = None
    part: str
    text: str
    indicator: str
    reversed: bool = False
    safety_question: bool = False
    part_kn: Optional[str] = None
    text_kn: Optional[str] = None

class QuestionUpdate(BaseModel):
    part: Optional[str] = None
    text: Optional[str] = None
    indicator: Optional[str] = None
    reversed: Optional[bool] = None
    safety_question: Optional[bool] = None
    sort_order: Optional[int] = None
    active: Optional[bool] = None
    part_kn: Optional[str] = None
    text_kn: Optional[str] = None

class SeedBody(BaseModel):
    category: Optional[str] = None

class SiteConfigBody(BaseModel):
    configs: dict

class PaymentBody(BaseModel):
    confirmed: bool

class InstitutionBody(BaseModel):
    name: str

class SectionBody(BaseModel):
    name: str


# ── Utility ───────────────────────────────────────────────────────────────────

def _rows(cur) -> list[dict]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _fmt(row: dict, *keys):
    for k in keys:
        if row.get(k):
            row[k] = row[k].isoformat()
    return row


# ── Auth routes ───────────────────────────────────────────────────────────────

@app.post('/api/auth/register', responses=_R400)
def register(body: RegisterBody):
    if body.service == 'mindcheck' and not body.category:
        raise HTTPException(400, 'All fields are required.')
    if not all([body.name, body.email, body.password]):
        raise HTTPException(400, 'All fields are required.')

    with db() as cur:
        cur.execute('SELECT id FROM users WHERE email = %s', (body.email,))
        if cur.fetchone():
            raise HTTPException(400, 'Email already registered.')

        hashed = bcrypt.hashpw(body.password.encode(), bcrypt.gensalt()).decode()
        institution = body.institution if body.institution and body.institution != 'none' else None
        cur.execute(
            'INSERT INTO users (name, email, password, category, institution, email_verified, status, service, grade) '
            'VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s)',
            (body.name, body.email, hashed, body.category, institution, 'pending', body.service, body.grade)
        )

    return {'ok': True}


def _log_activity(user_id, user_name, user_email, action, ip_address, session_id=None):
    try:
        with db() as cur:
            cur.execute(
                'INSERT INTO activity_logs (user_id, user_name, user_email, action, ip_address, session_id) '
                'VALUES (%s, %s, %s, %s, %s, %s)',
                (user_id, user_name, user_email, action, ip_address, session_id)
            )
    except Exception as exc:
        print(f'[log] failed: {exc}', flush=True)


@app.post('/api/auth/login', responses=_R400)
def login(body: LoginBody, request: Request, background_tasks: BackgroundTasks):
    with db() as cur:
        cur.execute(
            'SELECT id, name, email, password, role, category, institution, email_verified, status, service, grade '
            'FROM users WHERE email = %s',
            (body.email,)
        )
        row = cur.fetchone()

    if not row:
        raise HTTPException(400, 'Invalid email or password.')

    uid, name, email, pw_hash, role, category, institution, email_verified, status, service, grade = row

    if not email_verified:
        raise HTTPException(400, 'Please verify your email first.')
    if status == 'pending':
        raise HTTPException(400, 'Your account is pending admin approval.')
    if status == 'declined':
        raise HTTPException(400, 'Your account registration was declined.')
    if status == 'disabled':
        raise HTTPException(400, 'Your account has been disabled. Please contact the administrator.')
    if not bcrypt.checkpw(body.password.encode(), pw_hash.encode()):
        raise HTTPException(400, 'Invalid email or password.')

    ip = request.client.host if request.client else None
    session_id = f'{uid}_{int(datetime.now(timezone.utc).timestamp())}'
    background_tasks.add_task(_log_activity, uid, name, email, 'login', ip, session_id)

    payload = {'id': uid, 'name': name, 'email': email, 'role': role, 'category': category,
               'institution': institution, 'session_id': session_id,
               'service': service or 'mindcheck', 'grade': grade}
    return {'token': make_token(payload), 'user': payload}


@app.post('/api/auth/logout')
def logout_log(request: Request, background_tasks: BackgroundTasks):
    try:
        user = get_current_user(request)
        ip = request.client.host if request.client else None
        background_tasks.add_task(
            _log_activity, user['id'], user['name'], user['email'], 'logout', ip, user.get('session_id')
        )
    except Exception:
        pass
    return {'ok': True}


@app.post('/api/auth/forgot-password')
def forgot_password(body: ForgotPasswordBody, background_tasks: BackgroundTasks):
    with db() as cur:
        cur.execute('SELECT id FROM users WHERE email = %s', (body.email,))
        row = cur.fetchone()
        if row:
            otp = make_otp()
            cur.execute(
                "UPDATE users SET otp = %s, otp_expires_at = NOW() + INTERVAL '15 minutes' WHERE id = %s",
                (otp, row[0])
            )
            background_tasks.add_task(send_password_reset_email, body.email, otp)
    # Always respond ok — don't reveal whether the email is registered.
    return {'ok': True}


@app.post('/api/auth/reset-password', responses=_R400)
def reset_password(body: ResetPasswordBody):
    if len(body.newPassword) < 6:
        raise HTTPException(400, 'Password must be at least 6 characters.')
    with db() as cur:
        cur.execute(
            'SELECT id FROM users WHERE email = %s AND otp = %s AND otp_expires_at > NOW()',
            (body.email, body.otp.strip())
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(400, 'Invalid or expired code.')
        hashed = bcrypt.hashpw(body.newPassword.encode(), bcrypt.gensalt()).decode()
        cur.execute(
            'UPDATE users SET password = %s, otp = NULL, otp_expires_at = NULL WHERE id = %s',
            (hashed, row[0])
        )
    return {'ok': True}


# ── Questionnaire routes ──────────────────────────────────────────────────────

@app.post('/api/questionnaire/submit', responses=_R401)
async def submit(body: SubmitBody, request: Request, background_tasks: BackgroundTasks):
    user = get_current_user(request)

    with db() as cur:
        cur.execute('SELECT name, email FROM users WHERE id = %s', (user['id'],))
        name, email = cur.fetchone()
        # Keep a copy of the questions as they were answered — questions can be
        # replaced later by a new PDF, and old results must still show the right text.
        cur.execute('SELECT id, text, safety_question FROM questions WHERE category_id = %s', (body.category,))
        snapshot = {str(qid): {'text': text, 'safety_question': safety} for qid, text, safety in cur.fetchall()}
        cur.execute(
            'INSERT INTO submissions '
            '(user_id, user_name, user_email, category, answers, score, total, level, label, action, safety_flag, '
            'section, questions_snapshot) '
            'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
            (user['id'], name, email, body.category, json.dumps(body.answers),
             body.score, body.total, body.level, body.label, body.action, body.safety_flag,
             body.section or None, json.dumps(snapshot))
        )
        submission_id = cur.fetchone()[0]

    if body.questions and body.categoryLabel:
        background_tasks.add_task(
            _store_analysis, submission_id, body.category, body.categoryLabel, body.label,
            body.action, body.answers, body.questions
        )

    if body.categoryLabel:
        background_tasks.add_task(
            _store_score_check, submission_id, body.category, body.categoryLabel, body.answers,
            body.score, body.total, body.level, body.label
        )

    return {'ok': True}


@app.get('/api/user/results', responses=_R401)
def user_results(request: Request):
    user = get_current_user(request)
    with db() as cur:
        cur.execute(
            'SELECT id, category, score, total, level, label, admin_action, '
            'safety_flag, admin_notes, result_released, released_at, submitted_at, payment_confirmed '
            'FROM submissions WHERE user_id = %s '
            'ORDER BY submitted_at DESC',
            (user['id'],)
        )
        rows = [_fmt(r, 'released_at', 'submitted_at') for r in _rows(cur)]
    return {'ok': True, 'results': rows}


# ── Admin routes ──────────────────────────────────────────────────────────────

@app.get('/api/admin/pending-users', responses=_RAUTH)
def pending_users(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            "SELECT id, name, email, category, institution, email_verified, created_at FROM users "
            "WHERE status = 'pending' AND role != 'admin' ORDER BY created_at ASC"
        )
        rows = [_fmt(r, 'created_at') for r in _rows(cur)]
    return {'ok': True, 'users': rows}


@app.get('/api/admin/submissions', responses=_RAUTH)
def admin_submissions(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            'SELECT s.id, s.user_id, s.user_name, s.user_email, s.category, s.answers, s.score, s.total, '
            's.level, s.label, s.action, s.admin_action, s.safety_flag, s.ai_analysis, s.score_check, '
            's.result_released, s.admin_notes, s.released_at, s.submitted_at, s.section, '
            's.payment_confirmed, s.questions_snapshot, u.institution '
            'FROM submissions s LEFT JOIN users u ON s.user_id = u.id '
            'ORDER BY s.safety_flag DESC, s.submitted_at DESC'
        )
        rows = [_fmt(r, 'released_at', 'submitted_at') for r in _rows(cur)]
    return {'ok': True, 'submissions': rows}


# ── Career-fit re-scoring (10th/12th counselling) ──────────────────────────────
# Mirrors src/data/questions.js:calculateCareerFitResult — the dominant-part rubric
# from the counselling PDF, as opposed to the mental-health Healthy/Distress scale.
_CAREER_PROFILES = {
    'counselling-10th': {
        1: ('The Analytical / Scientific Mind', '#22c55e',
            'Recommended Stream: Science (PCM/PCB). Explore Careers In: Engineering, Data Science, Medicine, Research, Architecture.'),
        2: ('The Creative / Expressive Mind', '#e879f9',
            'Recommended Stream: Arts & Humanities. Explore Careers In: Design, Journalism, Literature, Fine Arts, Media, Law.'),
        3: ('The Enterprising / Leadership Mind', '#f59e0b',
            'Recommended Stream: Commerce / Business. Explore Careers In: Management, Finance, Entrepreneurship, Marketing, Corporate Law.'),
        4: ('The Empathetic / Social Mind', '#0d9488',
            'Recommended Stream: Humanities or Science (PCB). Explore Careers In: Psychology, Healthcare, Teaching, Social Work, Public Policy.'),
        5: ('The Practical / Technical Mind', '#3b82f6',
            'Recommended Stream: Science (Computer Science) or Vocational/Diploma Tracks. Explore Careers In: IT/Software, Robotics, Applied Engineering, Digital Media, Skilled Trades.'),
        'multi': ('The Multipotentialite', '#a855f7',
            'Recommended Action: Focus on interdisciplinary combinations (e.g., Commerce with Math, Arts with Economics). Encourage shadowing professionals to narrow down practical interests.'),
    },
    'counselling-12th': {
        1: ('The Deep Tech / Analytical Mind', '#22c55e',
            'Target Degrees: B.Tech / B.E. (Computer Science, Mechanical, AI), B.Sc. (Physics, Mathematics, Data Science). Action: Focus on entrance exams (JEE, etc.) and build a portfolio of coding or hardware projects.'),
        2: ('The Creative / Design Mind', '#e879f9',
            'Target Degrees: B.Arch, B.Des (UI/UX, Product Design), B.A. (Journalism, Mass Comm, Fine Arts). Action: Begin compiling a strong visual portfolio or writing samples. Look into design entrance exams (NID, NIFT, NATA).'),
        3: ('The Enterprise / Strategic Mind', '#f59e0b',
            'Target Degrees: BBA, B.Com (Hons), CA / CS / CFA tracks, Integrated Law (BBA LLB). Action: Participate in business case competitions. Research management entrance exams (IPMAT, CUET) or CA foundational courses.'),
        4: ('The Health / Society Mind', '#0d9488',
            'Target Degrees: MBBS, BDS, B.Sc. (Psychology, Nursing), B.A. (Political Science, Sociology), BA LLB. Action: Prepare for medical entrances (NEET) or law entrances (CLAT). Consider volunteering with NGOs to build a social work profile.'),
        5: ('The Applied / Operational Mind', '#3b82f6',
            'Target Degrees/Certifications: B.Sc. (Hospitality / Hotel Management), Commercial Pilot Training, Culinary Arts, Supply Chain Diplomas. Action: Research specialized training academies rather than traditional universities. Look for immediate internships in the hospitality or operations sector.'),
    },
}
_OPTION_SCORE = {'A': 1, 'B': 2, 'C': 3, 'D': 4}


def _score_career_fit(category: str, answers: dict) -> dict:
    part_hits = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    score = 0
    total = 0
    for qid, answer in answers.items():
        if answer not in _OPTION_SCORE:
            continue
        total += 1
        score += _OPTION_SCORE[answer]
        part = ((int(qid) - 1) // 10) + 1
        if part in part_hits and answer in ('C', 'D'):
            part_hits[part] += 1

    profiles = _CAREER_PROFILES[category]
    max_hits = max(part_hits.values())
    top_parts = [p for p, hits in part_hits.items() if hits == max_hits]

    if category == 'counselling-10th' and len(top_parts) > 1:
        title, color, action = profiles['multi']
    else:
        title, color, action = profiles[top_parts[0]]

    return {'score': score, 'total': total, 'level': 'career', 'label': title, 'action': action, 'color': color}


@app.post('/api/admin/backfill-career-fit', responses=_RAUTH)
def backfill_career_fit(request: Request):
    get_admin(request)
    updated = 0
    with db() as cur:
        cur.execute(
            "SELECT id, category, answers FROM submissions WHERE category IN ('counselling-10th', 'counselling-12th')"
        )
        rows = _rows(cur)
        for r in rows:
            result = _score_career_fit(r['category'], r['answers'])
            cur.execute(
                'UPDATE submissions SET score = %s, total = %s, level = %s, label = %s, action = %s WHERE id = %s',
                (result['score'], result['total'], result['level'], result['label'], result['action'], r['id'])
            )
            updated += 1
    return {'ok': True, 'updated': updated}


def _export_query(institution: Optional[str], section: Optional[str]):
    sql = (
        'SELECT s.id, s.user_name, s.user_email, u.institution, s.section, s.category, '
        's.score, s.total, s.level, s.label, s.action, s.admin_action, s.ai_analysis, '
        's.admin_notes, s.safety_flag, s.result_released, s.released_at, s.submitted_at, s.payment_confirmed '
        'FROM submissions s LEFT JOIN users u ON s.user_id = u.id WHERE 1=1'
    )
    params: list = []
    if institution:
        sql += ' AND u.institution = %s'
        params.append(institution)
    if section:
        sql += ' AND s.section = %s'
        params.append(section)
    return sql + ' ORDER BY s.submitted_at DESC', params


def _export_fname(institution: Optional[str], section: Optional[str]) -> str:
    suffix = (f'_{institution.replace(" ", "_")}' if institution else '') + \
             (f'_{section.replace(" ", "_")}' if section else '')
    return f'mindcheck{suffix}_results.csv'


def _csv_row(r: dict) -> list:
    return [
        r['id'], r['user_name'], r['user_email'],
        r.get('institution') or '', r.get('section') or '',
        r['category'], r['score'], r['total'] * 4,
        r['level'], r['label'],
        r.get('action') or '', r.get('admin_action') or '',
        r.get('ai_analysis') or '', r.get('admin_notes') or '',
        'Yes' if r['safety_flag'] else 'No',
        'Yes' if r['result_released'] else 'No',
        r.get('released_at') or '', r['submitted_at'] or '',
        'Yes' if r.get('payment_confirmed') else 'No',
    ]


@app.get('/api/admin/export/csv', responses=_RAUTH)
def export_csv(request: Request, institution: Optional[str] = None, section: Optional[str] = None):
    get_admin(request)
    sql, params = _export_query(institution, section)

    with db() as cur:
        cur.execute(sql, params)
        rows = _rows(cur)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'ID', 'Name', 'Email', 'Institution', 'Section', 'Category',
        'Score', 'Max Score', 'Level', 'Result Label',
        'PDF Analysis', 'Admin Answer', 'AI Assessment', 'Team Notes',
        'Safety Flag', 'Released', 'Released Date', 'Submitted Date', 'Payment Received',
    ])
    for r in rows:
        writer.writerow(_csv_row(r))

    fname = _export_fname(institution, section)

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type='text/csv',
        headers={'Content-Disposition': f'attachment; filename="{fname}"'},
    )


@app.get('/api/admin/stats', responses=_RAUTH)
def admin_stats(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute("SELECT COUNT(*) FROM users WHERE status = 'pending' AND email_verified = TRUE")
        pending = cur.fetchone()[0]
        cur.execute('SELECT COUNT(*) FROM submissions')
        total = cur.fetchone()[0]
        cur.execute('SELECT COUNT(*) FROM submissions WHERE safety_flag = TRUE AND result_released = FALSE')
        flags = cur.fetchone()[0]
    return {'ok': True, 'pendingUsers': pending, 'totalSubmissions': total, 'unreviewedSafetyFlags': flags}


@app.post('/api/admin/approve-user/{uid}', responses=_RAUTH)
def approve_user(uid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            "UPDATE users SET status = 'approved', email_verified = TRUE WHERE id = %s", (uid,)
        )
    return {'ok': True}


@app.post('/api/admin/decline-user/{uid}', responses=_RAUTH)
def decline_user(uid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute("UPDATE users SET status = 'declined' WHERE id = %s", (uid,))
    return {'ok': True}


@app.delete('/api/admin/users/{uid}', responses=_RAUTH)
def delete_user(uid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute("DELETE FROM submissions WHERE user_id = %s", (uid,))
        cur.execute("DELETE FROM users WHERE id = %s AND role != 'admin'", (uid,))
    return {'ok': True}


@app.delete('/api/admin/wipe-pending', responses=_RAUTH)
def wipe_pending_users(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            "DELETE FROM users WHERE role = 'user' AND (status = 'pending' OR email_verified = FALSE)"
        )
        deleted = cur.rowcount
    return {'ok': True, 'deleted': deleted}


@app.post('/api/admin/release-result/{sub_id}', responses=_RAUTH)
def release_result(sub_id: int, body: ReleaseBody, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            'UPDATE submissions SET result_released = TRUE, admin_notes = %s, '
            'admin_action = %s, released_at = NOW() '
            'WHERE id = %s',
            (body.adminNotes or None, body.adminAction or None, sub_id)
        )
    return {'ok': True}


@app.put('/api/admin/edit-result/{sub_id}', responses=_RAUTH)
def edit_result(sub_id: int, body: ReleaseBody, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            'UPDATE submissions SET admin_notes = %s, admin_action = %s '
            'WHERE id = %s',
            (body.adminNotes or None, body.adminAction or None, sub_id)
        )
    return {'ok': True}


@app.post('/api/admin/submissions/{sub_id}/payment', responses=_RAUTH)
def mark_payment(sub_id: int, body: PaymentBody, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('UPDATE submissions SET payment_confirmed = %s WHERE id = %s', (body.confirmed, sub_id))
    return {'ok': True}


@app.get('/api/admin/members', responses=_RAUTH)
def admin_members(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            "SELECT id, name, email, category, status, email_verified, institution, created_at "
            "FROM users WHERE role != 'admin' ORDER BY created_at DESC"
        )
        rows = [_fmt(r, 'created_at') for r in _rows(cur)]
    return {'ok': True, 'members': rows}


@app.post('/api/admin/disable-user/{uid}', responses=_RAUTH)
def disable_user(uid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute("UPDATE users SET status = 'disabled' WHERE id = %s AND role != 'admin'", (uid,))
    return {'ok': True}


@app.post('/api/admin/enable-user/{uid}', responses=_RAUTH)
def enable_user(uid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute("UPDATE users SET status = 'approved' WHERE id = %s", (uid,))
    return {'ok': True}


@app.get('/api/admin/logs', responses=_RAUTH)
def admin_logs(request: Request, search: Optional[str] = None, limit: int = 200):
    get_admin(request)
    with db() as cur:
        if search:
            cur.execute(
                'SELECT id, user_id, user_name, user_email, action, ip_address, session_id, created_at '
                'FROM activity_logs WHERE user_name ILIKE %s OR user_email ILIKE %s '
                'ORDER BY created_at DESC LIMIT %s',
                (f'%{search}%', f'%{search}%', limit)
            )
        else:
            cur.execute(
                'SELECT id, user_id, user_name, user_email, action, ip_address, session_id, created_at '
                'FROM activity_logs ORDER BY created_at DESC LIMIT %s',
                (limit,)
            )
        rows = [_fmt(r, 'created_at') for r in _rows(cur)]
    return {'ok': True, 'logs': rows}


@app.get('/api/config')
def get_site_config():
    with db() as cur:
        cur.execute('SELECT key, value FROM site_config')
        rows = cur.fetchall()
    return {'ok': True, 'config': {r[0]: r[1] for r in rows}}


@app.put('/api/admin/config', responses=_RAUTH)
def update_site_config(body: SiteConfigBody, request: Request):
    get_admin(request)
    with db() as cur:
        for key, value in body.configs.items():
            cur.execute(
                'INSERT INTO site_config (key, value) VALUES (%s, %s) '
                'ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()',
                (str(key), str(value))
            )
    return {'ok': True}


# ── Institution routes (public + user) ───────────────────────────────────────

@app.get('/api/institutions')
def get_institutions():
    with db() as cur:
        cur.execute('SELECT id, name FROM institutions ORDER BY name ASC')
        rows = _rows(cur)
    return {'ok': True, 'institutions': rows}


@app.get('/api/user/sections', responses=_R401)
def user_sections(request: Request):
    user = get_current_user(request)
    institution_name = user.get('institution')
    if not institution_name:
        return {'ok': True, 'sections': []}
    with db() as cur:
        cur.execute(
            'SELECT s.id, s.name FROM institution_sections s '
            'JOIN institutions i ON s.institution_id = i.id '
            'WHERE i.name = %s ORDER BY s.name ASC',
            (institution_name,)
        )
        rows = _rows(cur)
    return {'ok': True, 'sections': rows}


# ── Admin institution routes ──────────────────────────────────────────────────

@app.get('/api/admin/institutions', responses=_RAUTH)
def admin_get_institutions(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('SELECT id, name FROM institutions ORDER BY name ASC')
        insts = _rows(cur)
        for inst in insts:
            cur.execute(
                'SELECT id, name FROM institution_sections WHERE institution_id = %s ORDER BY name ASC',
                (inst['id'],)
            )
            inst['sections'] = _rows(cur)
    return {'ok': True, 'institutions': insts}


@app.post('/api/admin/institutions', responses={**_RAUTH, **_R400})
def admin_add_institution(body: InstitutionBody, request: Request):
    get_admin(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(400, 'Institution name is required.')
    with db() as cur:
        cur.execute(
            'INSERT INTO institutions (name) VALUES (%s) ON CONFLICT (name) DO NOTHING RETURNING id',
            (name,)
        )
        if not cur.fetchone():
            raise HTTPException(400, 'Institution already exists.')
    return {'ok': True}


@app.delete('/api/admin/institutions/{inst_id}', responses=_RAUTH)
def admin_delete_institution(inst_id: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('DELETE FROM institutions WHERE id = %s', (inst_id,))
    return {'ok': True}


@app.post('/api/admin/institutions/{inst_id}/sections', responses={**_RAUTH, **_R400})
def admin_add_section(inst_id: int, body: SectionBody, request: Request):
    get_admin(request)
    name = body.name.strip()
    if not name:
        raise HTTPException(400, 'Section name is required.')
    with db() as cur:
        cur.execute(
            'INSERT INTO institution_sections (institution_id, name) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id',
            (inst_id, name)
        )
        if not cur.fetchone():
            raise HTTPException(400, 'Section already exists for this institution.')
    return {'ok': True}


@app.delete('/api/admin/institution-sections/{sec_id}', responses=_RAUTH)
def admin_delete_section(sec_id: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('DELETE FROM institution_sections WHERE id = %s', (sec_id,))
    return {'ok': True}


# ── Questions routes ──────────────────────────────────────────────────────────

@app.get('/api/questions/{category}', responses=_R401)
def get_questions(category: str, request: Request):
    get_current_user(request)
    with db() as cur:
        cur.execute(
            'SELECT id, category_id, sort_order, part, text, indicator, reversed, safety_question, '
            'part_kn, text_kn FROM questions WHERE category_id = %s AND active = TRUE ORDER BY sort_order ASC',
            (category,)
        )
        rows = _rows(cur)
    return {'ok': True, 'questions': rows}


@app.get('/api/admin/questions', responses=_RAUTH)
def admin_get_questions(request: Request, category: Optional[str] = None):
    get_admin(request)
    with db() as cur:
        if category:
            cur.execute('SELECT * FROM questions WHERE category_id = %s ORDER BY sort_order ASC', (category,))
        else:
            cur.execute('SELECT * FROM questions ORDER BY category_id, sort_order ASC')
        rows = _rows(cur)
    return {'ok': True, 'questions': rows}


@app.post('/api/admin/questions', responses={**_RAUTH, **_R400})
def admin_create_question(body: QuestionBody, request: Request):
    get_admin(request)
    if not body.category_id or not body.part or not body.text or not body.indicator:
        raise HTTPException(400, 'category_id, part, text, and indicator are required.')
    with db() as cur:
        cur.execute('SELECT COALESCE(MAX(sort_order), 0) FROM questions WHERE category_id = %s', (body.category_id,))
        sort_order = cur.fetchone()[0] + 1
        cur.execute(
            'INSERT INTO questions (category_id, sort_order, part, text, indicator, reversed, safety_question, '
            'part_kn, text_kn) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *',
            (body.category_id, sort_order, body.part, body.text, body.indicator, body.reversed, body.safety_question,
             body.part_kn or None, body.text_kn or None)
        )
        row = dict(zip([d[0] for d in cur.description], cur.fetchone()))
    return {'ok': True, 'question': row}


@app.put('/api/admin/questions/{qid}', responses={**_RAUTH, **_R404})
def admin_update_question(qid: int, body: QuestionUpdate, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute(
            'UPDATE questions SET '
            'part = COALESCE(%s, part), text = COALESCE(%s, text), '
            'indicator = COALESCE(%s, indicator), reversed = COALESCE(%s, reversed), '
            'safety_question = COALESCE(%s, safety_question), '
            'sort_order = COALESCE(%s, sort_order), active = COALESCE(%s, active), '
            'part_kn = COALESCE(%s, part_kn), text_kn = COALESCE(%s, text_kn) '
            'WHERE id = %s RETURNING *',
            (body.part, body.text, body.indicator, body.reversed, body.safety_question,
             body.sort_order, body.active, body.part_kn, body.text_kn, qid)
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, 'Question not found.')
        q = dict(zip([d[0] for d in cur.description], row))
    return {'ok': True, 'question': q}


@app.delete('/api/admin/questions/{qid}', responses=_RAUTH)
def admin_delete_question(qid: int, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('DELETE FROM questions WHERE id = %s', (qid,))
    return {'ok': True}


@app.post('/api/admin/questions/seed', responses={**_RAUTH, **_R500})
async def admin_seed_questions(body: SeedBody, request: Request, background_tasks: BackgroundTasks):
    """Reset to Original Questions: re-read the original PDF(s) in question-pdfs/."""
    get_admin(request)
    categories = [body.category] if body.category else list(qp.CATEGORY_NAMES)
    for cat in categories:
        pdf = qp.bundled_pdf(cat)
        if not pdf:
            continue
        qs = await _extract_questions(pdf)
        count, missing = _replace_questions(
            cat, [(q['part'], q['text'], q['indicator'], q['reversed'], q['safety_question']) for q in qs])
        with db() as cur:
            cur.execute(
                'INSERT INTO question_pdfs (category_id, filename, pdf_base64, uploaded_at) VALUES (%s,%s,%s,NOW()) '
                'ON CONFLICT (category_id) DO UPDATE SET filename = EXCLUDED.filename, '
                'pdf_base64 = EXCLUDED.pdf_base64, uploaded_at = NOW()',
                (cat, qp.friendly_filename(cat), base64.b64encode(pdf).decode())
            )
        if missing:
            background_tasks.add_task(_translate_questions_kn, missing)
    return {'ok': True}


# ── Question PDFs: upload a PDF → its questions replace the category's ───────
# Flow: admin uploads → /preview reads the questions out of the PDF with AI
# (Gemini reads the PDF file itself, scans included; Groq gets the PDF's text
# as a fallback) → admin checks the list → /apply replaces the category's
# questions, keeps the PDF for download, and fills in Kannada in the background.

_MAX_PDF_BYTES = 8 * 1024 * 1024

_PDF_EXTRACT_PROMPT = (
    'You read questionnaire PDFs for a counselling platform and return their questions as JSON. '
    'Copy every question exactly as written in the PDF, in the same order — never reword, merge, '
    'skip, invent or translate questions. Ignore titles, instructions, answer-option lists, '
    'scoring rubrics and result descriptions.\n'
    'Return ONLY this JSON: {"questions": [{"section": str, "question": str, "note": str, '
    '"positive": bool, "urgent": bool}]}\n'
    '- section: the heading the question appears under, copied exactly (e.g. "Part 1: Mood and Emotions").\n'
    '- note: the indicator / explanation printed for that question, copied exactly; "" if there is none.\n'
    '- positive: true if the question is tagged [Positive question]. If the PDF has no such tags '
    'anywhere, true only if it says the low answer ("Rarely/Never") is the concern for that '
    'question, or the question asks about something good (hope, enjoyment, support).\n'
    '- urgent: true if the question is tagged [Urgent alert]. If the PDF has no such tags anywhere, '
    'true only for questions about self-harm, suicide, or wanting to disappear or not exist.\n'
    'Never include the [Positive question] / [Urgent alert] tags in the question text.'
)


def _clean(text) -> str:
    return re.sub(r'\s+', ' ', str(text or '')).strip()


def _parse_extracted(raw: str) -> list:
    raw = raw.strip()
    raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw)
    data = json.loads(raw[raw.find('{'): raw.rfind('}') + 1])
    out = []
    for q in data.get('questions', []):
        section = _clean(q.get('section'))
        text    = re.sub(r'^(?:Q\s*)?\d{1,3}\s*[.)]\s*', '', _clean(q.get('question')))
        tagged  = re.findall(r'\[\s*(positive question|urgent alert)\s*\]', text, flags=re.I)
        text    = re.sub(r'\s*\[\s*(?:positive question|urgent alert)\s*\]', '', text, flags=re.I).strip()
        if not section or not text:
            continue
        out.append({
            'part':            section[:150],
            'text':            text,
            'indicator':       re.sub(r'^(?:indicator|note|explanation)\s*[:\-]\s*', '', _clean(q.get('note')), flags=re.I),
            'reversed':        bool(q.get('positive')) or any(t.lower() == 'positive question' for t in tagged),
            'safety_question': bool(q.get('urgent'))   or any(t.lower() == 'urgent alert' for t in tagged),
        })
    return out


async def _extract_with_gemini(pdf_bytes: bytes) -> list:
    api_key = os.environ.get('GEMINI_API_KEY', '')
    if not api_key:
        raise ValueError('GEMINI_API_KEY not set')
    model = os.environ.get('GEMINI_MODEL', 'gemini-flash-lite-latest')
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
            headers={'x-goog-api-key': api_key},
            json={
                'system_instruction': {'parts': [{'text': _PDF_EXTRACT_PROMPT}]},
                'contents': [{'role': 'user', 'parts': [
                    {'inline_data': {'mime_type': 'application/pdf',
                                     'data': base64.b64encode(pdf_bytes).decode()}},
                    {'text': 'Extract every question from this PDF.'},
                ]}],
                'generationConfig': {'maxOutputTokens': 32000, 'temperature': 0,
                                     'responseMimeType': 'application/json'},
            },
        )
        resp.raise_for_status()
    parts = resp.json().get('candidates', [{}])[0].get('content', {}).get('parts', [])
    return _parse_extracted(''.join(p.get('text', '') for p in parts))


async def _extract_with_groq(pdf_bytes: bytes) -> list:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(pdf_bytes))
    text = '\n'.join((page.extract_text() or '') for page in reader.pages).strip()
    if not text:
        raise ValueError('No readable text in PDF')
    raw = await _call_groq_analysis(_PDF_EXTRACT_PROMPT, f'PDF text:\n\n{text[:60000]}', max_tokens=32000)
    return _parse_extracted(raw)


async def _extract_questions(pdf_bytes: bytes) -> list:
    direct = qp.read_layout(pdf_bytes)       # standard layout: exact, instant, no AI
    if direct:
        return direct
    try:
        qs = await _extract_with_gemini(pdf_bytes)
        if qs:
            return qs
    except Exception as exc:
        print(f'[pdf] Gemini extract failed, falling back to Groq: {exc}', flush=True)
    return await _extract_with_groq(pdf_bytes)


def _decode_pdf(pdf_base64: str) -> bytes:
    try:
        data = base64.b64decode(pdf_base64.split(',', 1)[-1], validate=False)
    except Exception:
        raise HTTPException(400, 'That file could not be read. Please upload a PDF.')
    if not data.startswith(b'%PDF'):
        raise HTTPException(400, 'That file is not a PDF.')
    if len(data) > _MAX_PDF_BYTES:
        raise HTTPException(400, 'The PDF is too big (max 8 MB).')
    return data


def _check_career_sections(category: str, questions: list):
    if category not in _CAREER_FIT_CATEGORIES:
        return
    bad = sorted({q['part'] for q in questions if not re.match(r'^\s*Part\s*[1-5]\b', q['part'], re.I)})
    if bad:
        raise HTTPException(400,
            'Career PDFs must group questions under "Part 1" to "Part 5", because career results '
            'are worked out per part. These headings do not fit: ' + '; '.join(bad[:5]))


class PdfPreviewBody(BaseModel):
    category: str
    pdf_base64: str

class PdfQuestion(BaseModel):
    part: str
    text: str
    indicator: str = ''
    reversed: bool = False
    safety_question: bool = False

class PdfApplyBody(BaseModel):
    category: str
    filename: str
    pdf_base64: str
    questions: list[PdfQuestion]


@app.get('/api/admin/question-pdfs', responses=_RAUTH)
def admin_list_question_pdfs(request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('SELECT category_id, filename, uploaded_at FROM question_pdfs')
        rows = _rows(cur)
    return {'ok': True, 'pdfs': rows}


@app.get('/api/admin/question-pdfs/{category}', responses={**_RAUTH, **_R404})
def admin_download_question_pdf(category: str, request: Request):
    get_admin(request)
    with db() as cur:
        cur.execute('SELECT filename, pdf_base64 FROM question_pdfs WHERE category_id = %s', (category,))
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, 'No PDF uploaded for this category yet.')
    safe_name = re.sub(r'[^\w.\- ]', '_', row[0]) or 'questions.pdf'
    return StreamingResponse(io.BytesIO(base64.b64decode(row[1])), media_type='application/pdf',
                             headers={'Content-Disposition': f'attachment; filename="{safe_name}"'})


@app.post('/api/admin/question-pdfs/preview', responses={**_RAUTH, **_R400})
async def admin_preview_question_pdf(body: PdfPreviewBody, request: Request):
    get_admin(request)
    pdf = _decode_pdf(body.pdf_base64)
    try:
        questions = await _extract_questions(pdf)
    except Exception as exc:
        print(f'[pdf] extract failed: {exc}', flush=True)
        raise HTTPException(502, 'Could not read questions from this PDF right now. Please try again in a minute.')
    if not questions:
        raise HTTPException(400, 'No questions were found in this PDF.')
    _check_career_sections(body.category, questions)
    return {'ok': True, 'questions': questions}


async def _translate_questions_kn(rows: list):
    """rows: [(id, part, text)]. Fills text_kn/part_kn; leaves them empty on failure."""
    parts = {}
    for qid, part, text in rows:
        try:
            if part not in parts:
                parts[part] = qp.kannada_for(part) or await _translate_one_kn(part)
            kn = qp.kannada_for(text) or await _translate_one_kn(text)
            with db() as cur:
                cur.execute('UPDATE questions SET text_kn = COALESCE(text_kn, %s), '
                            'part_kn = COALESCE(part_kn, %s) WHERE id = %s',
                            (kn, parts[part], qid))
        except Exception as exc:
            print(f'[pdf] Kannada translation failed for question {qid}: {exc}', flush=True)
        await asyncio.sleep(2)   # stay under free-tier rate limits


@app.post('/api/admin/question-pdfs/apply', responses={**_RAUTH, **_R400})
def admin_apply_question_pdf(body: PdfApplyBody, request: Request, background_tasks: BackgroundTasks):
    get_admin(request)
    if body.category not in {c for c in _all_category_ids()}:
        raise HTTPException(400, 'Unknown category.')
    pdf = _decode_pdf(body.pdf_base64)
    qs = [q for q in body.questions if q.part.strip() and q.text.strip()]
    if not qs:
        raise HTTPException(400, 'No questions to save.')
    _check_career_sections(body.category, [q.model_dump() for q in qs])

    rows = [(q.part.strip(), q.text.strip(), q.indicator.strip(), q.reversed, q.safety_question) for q in qs]
    count, missing = _replace_questions(body.category, rows)
    with db() as cur:
        cur.execute(
            'INSERT INTO question_pdfs (category_id, filename, pdf_base64, uploaded_at) VALUES (%s,%s,%s,NOW()) '
            'ON CONFLICT (category_id) DO UPDATE SET filename = EXCLUDED.filename, '
            'pdf_base64 = EXCLUDED.pdf_base64, uploaded_at = NOW()',
            (body.category, body.filename[:255] or 'questions.pdf', base64.b64encode(pdf).decode())
        )
    if missing:
        background_tasks.add_task(_translate_questions_kn, missing)
    return {'ok': True, 'count': count}


def _all_category_ids() -> set:
    return set(qp.CATEGORY_NAMES)


def _replace_questions(category: str, rows: list):
    """rows: [(part, text, indicator, reversed, safety)]. Replaces the category's
    questions, keeping Kannada for any English text already translated.
    Returns (count, [(id, part, text)] still needing Kannada)."""
    with db() as cur:
        cur.execute('SELECT part, part_kn, text, text_kn FROM questions WHERE category_id = %s', (category,))
        known = {}
        for part, part_kn, text, text_kn in cur.fetchall():
            if part_kn: known[part] = part_kn
            if text_kn: known[text] = text_kn
        cur.execute('DELETE FROM questions WHERE category_id = %s', (category,))
        missing = []
        for i, (part, text, indicator, rev, safety) in enumerate(rows, start=1):
            part_kn = known.get(part) or qp.kannada_for(part)
            text_kn = known.get(text) or qp.kannada_for(text)
            cur.execute(
                'INSERT INTO questions (category_id, sort_order, part, text, indicator, reversed, safety_question, '
                'part_kn, text_kn) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id',
                (category, i, part, text, indicator, rev, safety, part_kn, text_kn)
            )
            qid = cur.fetchone()[0]
            if not text_kn or not part_kn:
                missing.append((qid, part, text))
    return len(rows), missing


@app.on_event('startup')
async def _fill_missing_kannada():
    """After a deploy, translate any questions that still have no Kannada."""
    async def run():
        await asyncio.sleep(10)
        with db() as cur:
            cur.execute('SELECT id, part, text FROM questions WHERE text_kn IS NULL OR part_kn IS NULL ORDER BY id LIMIT 300')
            rows = cur.fetchall()
        if rows:
            print(f'[kannada] translating {len(rows)} questions in the background', flush=True)
            await _translate_questions_kn(rows)
    asyncio.create_task(run())


# ── Serve React SPA (production) ──────────────────────────────────────────────

_dist = Path(__file__).parent.parent / 'dist'

if _dist.exists():
    app.mount('/', StaticFiles(directory=str(_dist), html=True), name='spa')
