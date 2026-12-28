"""The built frontend as Flask serves it (frontend/out, built by `npm run build`; CI builds it before pytest).

These replace the tests of the old Jinja pages: the same assertions, moved to the exported HTML.
Component behaviour (industry highlighting, the login page) is in frontend/src/**/*.test.ts(x).
"""

import re

import pytest

from core.config import FRONTEND_DIR

pytestmark = pytest.mark.skipif(not (FRONTEND_DIR / "index.html").is_file(), reason="frontend is not built")

PAGES = ["/", "/pricing/", "/sales/", "/support/", "/industries/", "/about/"]
SITE = "https://chatbot0.smalltech.in"
HOST = {"Host": "chatbot0.smalltech.in"}


def page(client, path, **kwargs):
    """The HTML of a page, without React's `<!-- -->` text separators."""
    res = client.get(path, **kwargs)
    assert res.status_code == 200
    assert res.mimetype == "text/html"
    return res.get_data(as_text=True).replace("<!-- -->", "")


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("headers", [{}, HOST], ids=["run.app", "chatbot0.smalltech.in"])
def test_public_pages_render_on_every_host(client, path, headers):
    html = page(client, path, headers=headers)
    assert 'chatbot<span class="pub-wordmark__zero">0</span>' in html
    assert "/signup/" not in html  # no self-service sign-up: customers write to us
    assert "mailto:contact@smalltech.in" in html
    assert "© 2026 madhyamakist pvt ltd" in html or "&copy; 2026 madhyamakist pvt ltd" in html
    assert "sales0" not in html.lower()
    for phrase in ("small business", "small-business", "smb"):
        assert phrase not in html.lower()


@pytest.mark.parametrize("path", [p.rstrip("/") for p in PAGES if p != "/"])
def test_paths_work_without_the_trailing_slash(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize(
    "path,title",
    [
        ("/", "chatbot0, the AI chat agent for business websites and WhatsApp"),
        ("/pricing/", "Pricing on request, chatbot0"),
        ("/sales/", "AI sales agent for your website, chatbot0"),
        ("/support/", "AI customer support agent for your website, chatbot0"),
        ("/industries/", "chatbot0 for your industry"),
        ("/about/", "About chatbot0, by smallTech"),
    ],
)
def test_page_seo(client, path, title):
    html = page(client, path)
    assert f"<title>{title}</title>" in html
    assert f'<link rel="canonical" href="{SITE}{path}"/>' in html
    assert f'property="og:url" content="{SITE}{path}"' in html
    assert f'property="og:title" content="{title}"' in html
    assert 'name="description"' in html and 'name="twitter:card"' in html
    assert f'property="og:image" content="{SITE}/og-chatbot0.png"' in html
    # the current page is marked in the header nav
    if path not in ("/", "/pricing/"):  # /pricing/ is not in the nav
        assert f'aria-current="page" href="{path}">' in html


def test_landing_has_structured_data_and_links_zer0(client):
    html = page(client, "/")
    assert '"@type":"SoftwareApplication"' in html
    assert "https://zer0.smalltech.in" in html


def test_pricing_is_on_request_and_has_the_chat_ctas(client):
    html = page(client, "/pricing/")
    assert "Pricing on <span" in html and "request." in html
    assert "Chat with us" in html and "Chat on WhatsApp" in html
    assert "mailto:contact@smalltech.in" in html
    assert 'name="robots" content="noindex' in html


@pytest.mark.parametrize("path", PAGES)
def test_no_public_price_and_whatsapp_is_linked(client, path):
    html = page(client, path)
    visible = re.sub(r"<script.*?</script>", "", html, flags=re.S)  # Next's inline payload has `$1` references
    assert not re.search(r"\$\s?\d", visible)
    for phrase in ("Start free", "Free plan", "/month", "per month", "No credit card", "Sign up free"):
        assert phrase not in html
    assert "https://wa.me/919187878068" in html
    assert "Chat on WhatsApp" in html
    assert 'href="/pricing/"' not in html  # out of the nav and every call to action


def test_sitemap_leaves_pricing_out(client):
    xml = client.get("/sitemap.xml").get_data(as_text=True)
    assert "/sales/" in xml and "/pricing" not in xml


def test_nav_footer_and_new_pages_are_linked(client):
    html = page(client, "/sales/")
    for path in ("sales", "support", "industries", "about"):
        assert f'href="/{path}/"' in html
    assert "mailto:contact@smalltech.in" in html


def test_industries_lists_every_industry(client):
    html = page(client, "/industries/")
    for slug in ("e-commerce", "customer-service", "education", "enterprises", "healthcare", "insurance"):
        assert f'id="{slug}"' in html
    assert "pub-card--current" not in html  # nothing is highlighted without ?industry=


@pytest.mark.parametrize("path", ["/signup/", "/accept/"])
def test_the_sign_up_and_password_pages_are_gone(client, path):
    assert client.get(path).status_code == 404


def test_old_prefix_redirects(client):
    res = client.get("/chatbot0/pricing")
    assert res.status_code == 301 and res.headers["Location"].endswith("/pricing")
    res = client.get("/chatbot0/industries?industry=Education")
    assert res.headers["Location"].endswith("/industries?industry=Education")


@pytest.mark.parametrize("path", ["/domains/", "/prompt", "/chat-info/contact"])
def test_api_calls_reach_the_api_on_the_chatbot0_host(client, path):
    """These are API routes on every host, never the frontend."""
    method = client.patch if path == "/chat-info/contact" else client.post
    on_host = method(path, json={}, headers=HOST)
    assert on_host.status_code == method(path, json={}).status_code
    assert on_host.mimetype != "text/html"


def test_health_is_unchanged_on_the_chatbot0_host(client):
    assert client.get("/health", headers=HOST).status_code == client.get("/health").status_code


# ---------------------------------------------------------------- the chat widget


def test_embed_frame_is_served(client):
    res = client.get("/embed/?host=https%3A%2F%2Fexample.com&color=%23219EBC")
    assert res.status_code == 200 and res.mimetype == "text/html"
    html = res.get_data(as_text=True)
    assert "<title>chatbot0 chat</title>" in html
    assert 'content="noindex' in html  # the frame is not a page to index


def test_embed_frame_works_without_the_trailing_slash(client):
    assert client.get("/embed").status_code == 200


def test_embed_js_is_served_as_javascript_with_chatbot0_as_the_default_frame(client):
    res = client.get("/embed.js")
    assert res.status_code == 200
    assert "javascript" in res.mimetype
    js = res.get_data(as_text=True)
    assert '"https://chatbot0.smalltech.in/embed/"' in js
    # snippets installed before the widget moved still name zer0's frame; they are followed to the new one
    assert "zer0\\.smalltech\\.in\\/embed" in js
    # the contract with the frame: host origin and colour in the query, close and analytics messages back
    assert "?host=" in js and "&color=" in js
    assert "CLOSE_CHAT" in js and "ANALYTICS_EVENT" in js and "SEND_MESSAGE" in js


def test_embed_snippet_points_at_chatbot0s_widget(client):
    chunks = "".join(p.read_text(errors="ignore") for p in (FRONTEND_DIR / "_next" / "static" / "chunks").rglob("*.js"))
    assert "https://chatbot0.smalltech.in" in chunks and "/embed.js" in chunks


def test_widget_chat_contract_origin_selects_the_domain(client, monkeypatch):
    """The widget calls POST /chat?origin=<host site> and GET /history?origin=...: the API keeps taking both."""
    from api import chat as chat_api

    seen = {}

    def fake_reply(text, session_id, request_type, domain):
        seen["domain"] = domain
        return "stubbed"

    monkeypatch.setattr(chat_api, "get_bot_response", fake_reply)
    res = client.post(
        "/chat?origin=https%3A%2F%2Fexample.com",
        json={"input": "hi", "session_id": "0b8a6c0e-7a3c-4a5e-9d8f-111111111111", "request_type": "sales"},
    )
    assert res.status_code == 200
    assert res.get_json()["success"] is True
    assert seen["domain"]


def test_old_admin_urls_lead_to_the_login_page(client):
    for path in ("/chatbot0/admin/", "/chatbot0/admin/login", "/chatbot0/admin/whatsapp/abc"):
        res = client.get(path)
        assert res.status_code == 301 and res.headers["Location"].endswith("/login/")


# ---------------------------------------------------------------- the signed-in app (client-rendered pages)


@pytest.mark.parametrize(
    "path,title",
    [
        ("/login/", "Sign in, chatbot0"),
        ("/dashboard/", "Overview, chatbot0"),
        ("/dashboard/settings/", "Settings, chatbot0"),
    ],
)
def test_app_pages_are_served_and_not_indexed(client, path, title):
    html = page(client, path)
    assert f"<title>{title}</title>" in html
    assert 'name="robots" content="noindex' in html


def test_the_login_page_has_no_password_form(client):
    html = page(client, "/login/")
    assert 'type="password"' not in html and "Forgot your password" not in html


def test_analytics_skips_the_private_app_paths(client):
    js = client.get("/st-analytics.js").get_data(as_text=True)
    assert "login|accept" in js and "dashboard" in js
