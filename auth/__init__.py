"""Accounts: sign-in through Zer0 only, signed-cookie sessions, CSRF.

zer0.py verifies Zer0's tokens, staff.py maps a Zer0 sign-in to a chatbot0 user, repository.py owns the SQL,
service.py the rules, session.py the Flask session and the request guards. api/auth.py and api/zer0_login.py are
the HTTP layer.
"""
