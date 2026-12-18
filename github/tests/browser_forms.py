"""Test native form navigation with Chromium, HTTPS and an isolated fixture."""

import os
import secrets
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server


def run(folder):
    for name in ("RENDER", "PDS_REQUIRE_POSTGRES"):
        os.environ.pop(name, None)
    os.environ["DATABASE_URL"] = "sqlite:///" + str(
        Path(folder, "fixture.db").resolve()
    )
    os.environ["PDS_OWNER_CODE"] = code = secrets.token_urlsafe(32)
    password = secrets.token_urlsafe(24)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app import app
    from models import db, Account, Plan, now
    from flask import request

    # Match production origin checks and the Secure, __Host- cookies.
    app.config["HTTPS_ONLY"] = True
    with app.app_context():
        owner = Account(
            legacy=True, username="~t06-reserved", created=now().isoformat()
        )
        db.session.add(owner)
        db.session.flush()
        db.session.add(Plan(account_id=owner.id, title="fixture", minutes=10))
        db.session.commit()
    posts = []

    @app.after_request
    def observe(response):
        if request.method == "POST":
            origin = request.headers.get("Origin")
            field = (
                "same-origin"
                if origin == root
                else "null" if origin == "null" else "other"
            )
            posts.append((request.path, field, response.status_code))
            print(*posts[-1], flush=True)
        return response

    server = make_server("127.0.0.1", 0, app, ssl_context="adhoc", threaded=True)
    root = f"https://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.getenv("CHROMIUM_BIN")
            )
            print("Chromium", browser.version, flush=True)
            page = browser.new_page(ignore_https_errors=True)
            page.set_default_timeout(4500)

            def submit(path, **fields):
                form = page.locator(f'form[action="{path}"]').first
                for name, value in fields.items():
                    form.locator(f'input[name="{name}"]').fill(value)
                with page.expect_navigation(wait_until="load"):
                    form.locator("button").first.click()
                assert posts[-1] == (path, "same-origin", 303), posts[-1]

            page.goto(root + "/activate")
            submit(
                "/activate",
                code=code,
                username="owner07",
                password=password,
                confirm=password,
            )
            assert page.url == root + "/login?created=1"
            submit("/login", username="owner07", password=password)
            assert page.locator(".plan-title").inner_text() == "fixture"
            submit("/logout")
            assert page.url == root + "/login"
            page.goto(root + "/register")
            submit("/register", username="new07", password=password, confirm=password)
            submit("/login", username="new07", password=password)
            assert page.locator(".plan-title").count() == 0
            assert page.locator(".notebook.blank").count() == 1
            submit("/logout")
            assert len(posts) == 6
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        run(folder)
