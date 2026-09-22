"""
auth.py — thin wrapper around Supabase Auth for signup/login/logout.

Supabase Auth owns the actual user accounts (password hashing, the
auth.users table) — we never touch raw passwords ourselves beyond handing
them straight to Supabase. Once Supabase confirms who someone is, we store
their user id in Flask's own signed session cookie, and that cookie (not a
Supabase token) is what keeps them logged in on every later request.
"""

import os
from functools import wraps

from flask import jsonify, redirect, session, url_for
from supabase import create_client

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY")

supabase = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)


def sign_up(email, password):
    """Create a new account. Returns (user_id, error_message) — exactly one
    of the two is None."""
    try:
        result = supabase.auth.sign_up({"email": email, "password": password})
    except Exception as e:
        return None, str(e)
    if result.user is None:
        return None, "Couldn't create that account."
    return result.user.id, None


def sign_in(email, password):
    """Verify credentials against Supabase Auth. Returns (user_id, error_message).

    Surfaces Supabase's actual error text (e.g. "Email not confirmed") rather
    than a blanket "wrong password" — for a small personal app, an accurate
    error beats hiding it for user-enumeration reasons a bank login worries about."""
    try:
        result = supabase.auth.sign_in_with_password({"email": email, "password": password})
    except Exception as e:
        return None, str(e) or "Incorrect email or password."
    if result.user is None:
        return None, "Incorrect email or password."
    return result.user.id, None


def current_user_id():
    """The logged-in user's id, or None if nobody's signed in."""
    return session.get("user_id")


def login_required(view):
    """For full-page routes: redirect to /login if nobody's signed in."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user_id():
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def login_required_api(view):
    """For fetch()-driven routes: a redirect would just confuse the JS, so
    respond with a plain 401 instead."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user_id():
            return jsonify({"error": "Not logged in"}), 401
        return view(*args, **kwargs)
    return wrapped
