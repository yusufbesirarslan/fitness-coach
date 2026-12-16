"""app/services/email_templates.py — markalı auth e-posta şablonu testleri.

Hermetik: şablonlar saf fonksiyondur, ağ/SDK yoktur. Her şablonun
(subject, html, text) sözleşmesi, marka öğeleri ve güvenlik kuralları
(kod konu satırında olmaz, kullanıcı adı HTML-escape edilir) sınanır.
"""
import re

import pytest

from app.services import email_templates

_CODE = "123456"
_NAME = "yusuf"

_CODE_TEMPLATES = [
    email_templates.verification_code_email,
    email_templates.reset_code_email,
]
_ALL_TEMPLATES = [
    ("verification", lambda: email_templates.verification_code_email(_NAME, _CODE)),
    ("reset", lambda: email_templates.reset_code_email(_NAME, _CODE)),
    ("welcome", lambda: email_templates.welcome_email(_NAME)),
    ("password_changed", lambda: email_templates.password_changed_email(_NAME)),
]


# ── Sözleşme: (subject, html, text) + marka kabuğu ──────────────────────────

@pytest.mark.parametrize("label,build", _ALL_TEMPLATES)
def test_returns_subject_html_text_tuple(label, build):
    result = build()
    assert isinstance(result, tuple) and len(result) == 3
    subject, html, text = result
    assert subject and isinstance(subject, str)
    assert html.startswith("<!DOCTYPE html>")
    assert text and "<" not in text  # düz metin HTML içermez


@pytest.mark.parametrize("label,build", _ALL_TEMPLATES)
def test_shared_branding_in_every_email(label, build):
    _, html, _ = build()
    # Axis Signal kilidi: resmi holo işaret + "AxisAI" adı (mobil BrandMark).
    assert email_templates.BRAND_MARK_URL == "https://www.axisaiapp.com/icon-holo.png"
    assert 'src="%s"' % email_templates.BRAND_MARK_URL in html
    assert '>AxisAI</td>' in html
    assert email_templates._AXIS == "#2A62F5"          # tek marka mavisi
    assert "background-color:#2A62F5" not in html      # hiçbir auth e-postası butonlu değil
    assert email_templates._CANVAS in html             # açık tema satır-içi
    assert email_templates._DARK_CANVAS in html        # koyu tema <style>'da
    assert "prefers-color-scheme:dark" in html
    assert "Find your axis." in html                   # footer
    assert "x.com/axisaiapp" in html                   # sosyal bağlantılar
    assert 'lang="tr"' in html


@pytest.mark.parametrize("label,build", _ALL_TEMPLATES)
def test_retired_aurora_identity_is_gone(label, build):
    """BRAND-1: eski mor/camgöbeği Aurora Axis paleti ve AXIS·AI wordmark'ı yok."""
    _, html, _ = build()
    for legacy in ("#7C5CFF", "#07070D", "#0F1020", "#23264a", "#38E1FF",
                   "AXIS<span", "text-transform:uppercase"):
        assert legacy.lower() not in html.lower(), legacy


@pytest.mark.parametrize("label,build", _ALL_TEMPLATES)
def test_only_remote_resource_is_the_static_brand_mark(label, build):
    """İzleme pikseli yok: tek <img> statik, alıcıdan bağımsız marka işaretidir."""
    _, html, _ = build()
    assert html.count("<img") == 1
    resources = set(re.findall(r'\b(?:src|srcset|background)\s*=\s*"([^"]*)"', html, re.I))
    assert resources == {email_templates.BRAND_MARK_URL}
    assert "<link" not in html.lower() and "<script" not in html.lower()
    assert "@import" not in html and "url(" not in html
    assert "fonts.googleapis" not in html and "gstatic" not in html


_RETIRED_WEB_ROUTES = ("/verify", "/reset-password", "/login", "/forgot-password")


@pytest.mark.parametrize("language", ["tr", "en"])
@pytest.mark.parametrize("kind", ["verification", "reset", "welcome", "password_changed"])
def test_no_auth_email_links_to_the_web(kind, language, monkeypatch):
    """2026-12-15/16: every web CTA target was a 404 on www. Only the social links
    (and the password-changed support mailto) remain, in HTML and plain text."""
    from html.parser import HTMLParser

    links = []

    class Links(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                links.append(dict(attrs)["href"])

    base = "https://base.example"
    monkeypatch.setattr(email_templates, "APP_BASE_URL", base)
    build = {
        "verification": lambda: email_templates.verification_code_email(_NAME, _CODE, language),
        "reset": lambda: email_templates.reset_code_email(_NAME, _CODE, language),
        "welcome": lambda: email_templates.welcome_email(_NAME, language),
        "password_changed": lambda: email_templates.password_changed_email(_NAME, language),
    }[kind]
    _, html, text = build()
    Links().feed(html)
    expected = [url for _, url in email_templates._SOCIAL_LINKS]
    if kind == "password_changed":
        expected = ["mailto:hello@axisaiapp.com"] + expected
    assert links == expected
    assert base not in html and base not in text
    for route in _RETIRED_WEB_ROUTES:
        assert route not in html and route not in text, route


# ── Kod içeren şablonlar: kod gövdede VAR, konuda ASLA yok ──────────────────

@pytest.mark.parametrize("build", _CODE_TEMPLATES)
def test_code_in_body_and_text_never_in_subject(build):
    subject, html, text = build(_NAME, _CODE)
    assert _CODE in html
    assert _CODE in text
    assert _CODE not in subject  # konu satırları loglanır — kod sızmamalı


@pytest.mark.parametrize("build", _CODE_TEMPLATES)
def test_code_block_is_prominent(build):
    _, html, _ = build(_NAME, _CODE)
    if build is email_templates.verification_code_email:
        assert "font-size:40px" in html and "letter-spacing:6px" in html
    else:
        assert "font-size:32px" in html and "letter-spacing:8px" in html
    assert email_templates._MONO in html
    assert 'class="ax-code"' in html


@pytest.mark.parametrize("build", _CODE_TEMPLATES)
def test_code_never_in_inbox_preheader(build):
    """Gizli önizleme metni kodu taşımaz (bildirim/önizleme satırına düşmez)."""
    _, html, _ = build(_NAME, _CODE)
    start = html.index('<div style="display:none')
    preheader = html[start:html.index("</div>", start)]
    assert _CODE not in preheader
    assert html.index(_CODE) > html.index("</div>", start)


# ── Güvenlik: kullanıcı girdisi escape edilir ───────────────────────────────

@pytest.mark.parametrize("label,build", [
    ("verification", lambda n: email_templates.verification_code_email(n, _CODE)),
    ("reset", lambda n: email_templates.reset_code_email(n, _CODE)),
    ("welcome", lambda n: email_templates.welcome_email(n)),
    ("password_changed", lambda n: email_templates.password_changed_email(n)),
])
def test_name_is_html_escaped(label, build):
    _, html, _ = build('<img src=x onerror=alert(1)>')
    # Tek <img> statik marka işaretidir; saldırgan isim asla etiket olmaz.
    assert "<img src=x" not in html and "onerror=alert(1)>" not in html
    assert html.count("<img") == 1
    if label == "verification":
        assert "&lt;img" not in html  # verification always uses a neutral greeting
    else:
        assert "&lt;img" in html


@pytest.mark.parametrize("label,build", [
    ("verification", lambda n: email_templates.verification_code_email(n, _CODE)),
    ("welcome", lambda n: email_templates.welcome_email(n)),
])
def test_missing_name_falls_back_gracefully(label, build):
    subject, html, _ = build(None)
    assert "None" not in html
    assert "None" not in subject


# ── İçerik gereksinimleri ───────────────────────────────────────────────────

def test_welcome_subject_greets_by_name():
    assert "yusuf" in email_templates.welcome_email("yusuf")[0]


def test_password_changed_has_support_contact_and_security_advice():
    _, html, text = email_templates.password_changed_email(_NAME)
    assert "hello@axisaiapp.com" in html
    assert "hello@axisaiapp.com" in text
    assert "sıfırla" in html  # "sen yapmadıysan" güvenlik tavsiyesi

def test_reset_email_says_password_unchanged_if_not_requested():
    _, html, text = email_templates.reset_code_email(_NAME, _CODE)
    assert "şifren değişmedi" in html
    assert "şifren değişmedi" in text


@pytest.mark.parametrize("language,greeting", [("tr", "Merhaba,"), ("en", "Hi,")])
@pytest.mark.parametrize("name", ["onboarding", "onboarding_abc123", "user@example.com",
                                 "123e4567-e89b-12d3-a456-426614174000", "İpek", None])
def test_verification_never_uses_an_account_identifier_as_a_display_name(name, language, greeting):
    result = email_templates.verification_code_email(name, "012345", language=language)
    assert result == email_templates.verification_code_email(None, "012345", language=language)
    subject, html, text = result
    assert greeting in html and text.startswith(greeting + "\n\n")
    assert "012345" in html and "012345" in text and "012345" not in subject


# ── Doğrulama e-postası: web CTA'sı yok, kod uygulamaya girilir (2026-12-15) ──

_IN_APP_INSTRUCTION = {
    "tr": "Hesabını doğrulamak için bu kodu AxisAI uygulamasındaki doğrulama ekranına gir.",
    "en": "Enter this code on the verification screen in the AxisAI app to verify your account.",
}


@pytest.mark.parametrize("language", ["tr", "en"])
def test_verification_has_no_cta_and_no_web_route(language, monkeypatch):
    """The /verify CTA led to a 404 on the landing site. Only the social footer links remain."""
    from html.parser import HTMLParser

    links = []

    class Links(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                links.append(dict(attrs)["href"])

    base = "https://base.example"
    monkeypatch.setattr(email_templates, "APP_BASE_URL", base)
    subject, html, text = email_templates.verification_code_email("onboarding", _CODE, language)
    Links().feed(html)
    assert links == [url for _, url in email_templates._SOCIAL_LINKS]
    assert base not in html and base not in text
    assert "/verify" not in html and "/verify" not in text
    assert "background-color:%s" % email_templates._AXIS not in html  # no button
    for retired in ("Hesabını doğrula<", "Verify your account<"):
        assert retired not in html


@pytest.mark.parametrize("language", ["tr", "en"])
def test_verification_tells_the_user_to_enter_the_code_in_the_app(language):
    subject, html, text = email_templates.verification_code_email(None, _CODE, language)
    instruction = _IN_APP_INSTRUCTION[language]
    assert instruction in html and instruction in text
    # The code, greeting, security note and footer are kept, in order.
    greet, note = {"tr": ("Merhaba,", "Bu isteği sen yapmadıysan bu e-postayı yok sayabilirsin."),
                   "en": ("Hi,", "If you didn't request this, you can ignore this email.")}[language]
    assert text.index(greet) < text.index(_CODE) < text.index(instruction) < text.index(note)
    assert html.index(_CODE) < html.index(instruction) < html.index(note) \
        < html.index("Find your axis.")
    assert html.count('class="ax-code"') == 1 and "font-size:40px" in html


# ── Sıfırlama e-postası: web CTA'sı yok, kod uygulamaya girilir (2026-12-16) ──

_RESET_IN_APP_INSTRUCTION = {
    "tr": "Şifreni sıfırlamak için bu kodu AxisAI uygulamasındaki şifre sıfırlama ekranına gir.",
    "en": "Enter this code on the password reset screen in the AxisAI app to reset your password.",
}
_RESET_EXPIRY = {"tr": "Kod kısa süreliğine geçerlidir.", "en": "The code is valid for a short time."}
_RESET_NOTE = {
    "tr": "Bu isteği sen yapmadıysan şifren değişmedi; bu e-postayı yok sayabilirsin.",
    "en": "If you didn't request this, your password has not changed; you can ignore this email.",
}


@pytest.mark.parametrize("language", ["tr", "en"])
def test_reset_has_no_cta_and_no_web_route(language, monkeypatch):
    """The /reset-password CTA led to a 404 on the landing site. Only the social links remain."""
    from html.parser import HTMLParser

    links = []

    class Links(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                links.append(dict(attrs)["href"])

    base = "https://base.example"
    monkeypatch.setattr(email_templates, "APP_BASE_URL", base)
    subject, html, text = email_templates.reset_code_email(_NAME, _CODE, language)
    Links().feed(html)
    assert links == [url for _, url in email_templates._SOCIAL_LINKS]
    assert base not in html and base not in text
    assert "/reset-password" not in html and "/reset-password" not in text
    assert "background-color:%s" % email_templates._AXIS not in html  # no button
    for retired in ("Şifreni sıfırla<", "Reset your password<"):
        assert retired not in html.split("</h1>", 1)[1]  # the heading itself is kept


@pytest.mark.parametrize("language", ["tr", "en"])
def test_reset_tells_the_user_to_enter_the_code_in_the_app(language):
    subject, html, text = email_templates.reset_code_email(_NAME, _CODE, language)
    instruction = _RESET_IN_APP_INSTRUCTION[language]
    expiry, note = _RESET_EXPIRY[language], _RESET_NOTE[language]
    greet = {"tr": "Merhaba yusuf,", "en": "Hi yusuf,"}[language]
    assert instruction in html and instruction in text
    # Code, expiry, security note, greeting and footer are kept, in order.
    assert text.startswith(greet + "\n\n")
    assert text.index(_CODE) < text.index(instruction) < text.index(expiry) < text.index(note)
    assert expiry.lower().rstrip(".") in html.lower()  # in the intro line
    assert html.index(greet) < html.index(_CODE) < html.index(instruction) \
        < html.index(note) < html.index("Find your axis.")
    assert html.count('class="ax-code"') == 1 and "font-size:32px" in html


# ── Hoş geldin ve şifren-değişti: web CTA'sı yok, uygulamaya yönlendirir (2026-12-16) ──

@pytest.mark.parametrize("language,instruction,greet", [
    ("tr", "Başlamak için AxisAI uygulamasını aç.", "Merhaba yusuf,"),
    ("en", "Open the AxisAI app to get started.", "Hi yusuf,"),
])
def test_welcome_tells_the_user_to_open_the_app(language, instruction, greet):
    subject, html, text = email_templates.welcome_email(_NAME, language)
    assert instruction in html and instruction in text
    assert text.startswith(greet + "\n\n") and text.endswith(instruction + "\n")
    intro = {"tr": "hesabın hazır", "en": "your account is ready"}[language]
    assert html.index(intro) < html.index(instruction) < html.index("Find your axis.")
    for retired in ("Giriş yap", "Sign in"):
        assert retired not in html and retired not in text


@pytest.mark.parametrize("language,flow,warning,support", [
    ("tr", "AxisAI uygulamasının giriş ekranındaki “Şifreni mi unuttun?” seçeneğiyle şifreni sıfırla",
     "Sen yapmadıysan hemen", "Soruların için:"),
    ("en", "reset your password right away with “Forgot password?” on the AxisAI app's sign-in screen",
     "If you didn't,", "Questions?"),
])
def test_password_changed_points_to_the_native_forgot_password_flow(language, flow, warning, support):
    subject, html, text = email_templates.password_changed_email(_NAME, language)
    for part in (html, text):
        assert flow in part.replace("&#x27;", "'")
        assert warning in part
        assert "hello@axisaiapp.com" in part
    assert support in html
    assert html.index(flow.split("“")[0].strip()) < html.index("Find your axis.")
    assert "Şifreni sıfırla<" not in html and "Reset your password<" not in html
