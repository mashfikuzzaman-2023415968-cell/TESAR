"""Static checks of the dashboard HTML/CSS/JS (spec P11.4, P11.5).

No browser runs here: these tests read the files and check what can be
checked statically, including the WCAG AA contrast of the design tokens in
both themes, computed with the WCAG 2.x relative-luminance formula.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

from tests.helpers.procs import REPO

pytestmark = pytest.mark.ui

STATIC = REPO / "mdc" / "dashboard" / "static"
TEXT_TOKENS = ("--text", "--text-muted", "--accent", "--ok", "--warn", "--bad", "--info")
BACKGROUNDS = ("--surface", "--bg")
AA_TEXT = 4.5
SPEC_PALETTE = [
    "#0072B2",
    "#E69F00",
    "#009E73",
    "#CC79A7",
    "#D55E00",
    "#56B4E9",
    "#8C6D31",
    "#7B61FF",
    "#3BA99C",
    "#B8860B",
]
SINKS = re.compile(
    r"\b(innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|eval\s*\(|new\s+Function)"
)
EXEMPT = "forbidden-ok:"


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


class Tags(HTMLParser):
    """Collects start tags with their attributes, and the text inside buttons/labels."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None], list[str]]] = []
        self.stack: list[tuple[str, dict[str, str | None]]] = []
        self.button_text: list[tuple[dict[str, str | None], str]] = []
        self._buttons: list[tuple[dict[str, str | None], list[str]]] = []
        self.in_head = False
        self.head_tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        self.tags.append((tag, attributes, [t for t, _ in self.stack]))
        if tag == "head":
            self.in_head = True
        elif self.in_head:
            self.head_tags.append((tag, attributes))
        if tag == "button":
            self._buttons.append((attributes, []))
        if tag not in {"meta", "link", "input", "img", "br", "use", "rect", "path", "circle"}:
            self.stack.append((tag, attributes))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs), [t for t, _ in self.stack]))

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False
        if tag == "button" and self._buttons:
            attributes, text = self._buttons.pop()
            self.button_text.append((attributes, "".join(text).strip()))
        while self.stack:
            top, _ = self.stack.pop()
            if top == tag:
                break

    def handle_data(self, data: str) -> None:
        for _, text in self._buttons:
            text.append(data)


def parse(name: str) -> Tags:
    parser = Tags()
    parser.feed(read(name))
    return parser


def ids(name: str) -> set[str]:
    return {str(a["id"]) for _, a, _ in parse(name).tags if a.get("id")}


def theme_tokens(theme: str) -> dict[str, str]:
    css = read("tokens.css")
    tokens: dict[str, str] = {}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if f'[data-theme="{theme}"]' in selector:
            tokens.update(re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", body))
    return {k: v.strip() for k, v in tokens.items()}


def luminance(hex_color: str) -> float:
    value = hex_color.lstrip("#")
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ------------------------------------------------------------------ structure


def test_every_id_used_by_the_scripts_exists_in_its_page() -> None:
    app = read("app.js")
    used = set(re.findall(r"\$\(\"([A-Za-z0-9_-]+)\"\)", app))
    used |= set(re.findall(r"getElementById\(\"([A-Za-z0-9_-]+)\"\)", app))
    used |= set(re.findall(r"querySelector(?:All)?\(\"#([A-Za-z0-9_-]+)", app))
    assert len(used) > 50
    assert sorted(used - ids("index.html")) == []
    login_used = set(re.findall(r"getElementById\(\"([A-Za-z0-9_-]+)\"\)", read("login.js")))
    assert login_used and login_used <= ids("login.html")


def test_ids_are_unique() -> None:
    for page in ("index.html", "login.html"):
        found = [a["id"] for _, a, _ in parse(page).tags if a.get("id")]
        assert len(found) == len(set(found)), page


def test_theme_js_runs_in_head_without_defer_before_the_styles() -> None:
    for page in ("index.html", "login.html"):
        head = parse(page).head_tags
        scripts = [(i, a) for i, (t, a) in enumerate(head) if t == "script"]
        theme = [(i, a) for i, a in scripts if a.get("src") == "/static/theme.js"]
        assert theme, page
        index, attributes = theme[0]
        assert "defer" not in attributes and "async" not in attributes
        first_css = min(
            i for i, (t, a) in enumerate(head) if t == "link" and a.get("rel") == "stylesheet"
        )
        assert index < first_css, page
        others = [a for _, a in scripts if a.get("src") != "/static/theme.js"]
        assert all("defer" in a for a in others), page


def test_no_inline_scripts_styles_or_handlers() -> None:
    for page in ("index.html", "login.html"):
        text = read(page)
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", text, re.DOTALL):
            assert "src=" in match.group(1) and not match.group(2).strip()
        assert "<style" not in text
        for tag, attributes, _ in parse(page).tags:
            assert "style" not in attributes, tag
            assert not any(name.startswith("on") for name in attributes), tag


def test_no_external_urls_anywhere() -> None:
    for path in STATIC.iterdir():
        if path.suffix not in {".html", ".js", ".css", ".svg"}:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"(https?:)?//[a-z0-9.-]+\.[a-z]{2,}", line, re.IGNORECASE):
                assert EXEMPT in line and "w3.org/2000/svg" in line, (path.name, line)


def test_no_html_sinks_in_the_scripts() -> None:
    for name in ("app.js", "theme.js", "login.js"):
        assert not SINKS.search(read(name)), name
    assert "style=" not in read("app.js")  # colours go through style.setProperty


def test_referenced_static_files_exist() -> None:
    for page in ("index.html", "login.html"):
        for tag, attributes, _ in parse(page).tags:
            ref = attributes.get("src") or (attributes.get("href") if tag == "link" else None)
            if ref and str(ref).startswith("/static/"):
                assert (STATIC / str(ref).removeprefix("/static/")).is_file(), ref


def test_login_works_without_javascript() -> None:
    text = read("login.html")
    forms = [a for t, a, _ in parse("login.html").tags if t == "form"]
    assert forms == [{"method": "post", "action": "/login", "class": "login-form"}]
    inputs = [a for t, a, _ in parse("login.html").tags if t == "input"]
    assert any(a.get("name") == "token" and a.get("type") == "password" for a in inputs)
    assert '<button type="submit"' in text
    assert '<p id="login-error" hidden>That token did not match.</p>' in text
    toggle = [a for t, a, _ in parse("login.html").tags if a.get("id") == "toggle-token"]
    assert "hidden" in toggle[0]  # shown only when login.js runs


def test_every_form_control_has_a_label() -> None:
    tags = parse("index.html").tags
    labelled = {str(a["for"]) for t, a, _ in tags if t == "label" and a.get("for")}
    for tag, attributes, _ in tags:
        if tag in {"input", "select", "textarea"}:
            assert attributes.get("id") in labelled or attributes.get("aria-label"), attributes


def test_every_button_has_an_accessible_name() -> None:
    for page in ("index.html", "login.html"):
        for attributes, text in parse(page).button_text:
            assert text or attributes.get("aria-label"), attributes


def test_landmarks_and_headings_exist() -> None:
    tags = [t for t, _, _ in parse("index.html").tags]
    for landmark in ("header", "main", "nav", "section", "h2"):
        assert landmark in tags, landmark


# ------------------------------------------------------------------ design tokens


def test_both_themes_define_the_same_tokens() -> None:
    light, dark = theme_tokens("light"), theme_tokens("dark")
    assert light and set(light) == set(dark)
    spec = {
        "--bg",
        "--surface",
        "--surface-2",
        "--border",
        "--text",
        "--text-muted",
        "--accent",
        "--on-accent",
        "--ok",
        "--warn",
        "--bad",
        "--info",
        "--focus",
    }
    assert spec <= set(light)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_and_status_colours_meet_wcag_aa(theme: str) -> None:
    tokens = theme_tokens(theme)
    failures = []
    for fg in TEXT_TOKENS:
        for bg in BACKGROUNDS:
            ratio = contrast(tokens[fg], tokens[bg])
            if ratio < AA_TEXT:
                failures.append(f"{fg} on {bg}: {ratio:.2f}")
    ratio = contrast(tokens["--on-accent"], tokens["--accent"])
    if ratio < AA_TEXT:
        failures.append(f"--on-accent on --accent: {ratio:.2f}")
    assert failures == []


def test_contrast_formula_matches_known_values() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


def test_reduced_motion_is_respected() -> None:
    css = read("tokens.css")
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert "animation: none" in css and "transition: none" in css
    assert "prefers-reduced-motion" in read("app.js")  # the canvas hatching stops too


def test_worker_palette_matches_the_spec() -> None:
    app = read("app.js")
    found = re.findall(r'"(#[0-9A-Fa-f]{6})"', app.split("var PALETTE = [")[1].split("]")[0])
    assert found == SPEC_PALETTE
    assert 'var SLATE = "#64748B"' in app


def test_theme_choice_is_stored_under_the_spec_key() -> None:
    assert 'var KEY = "tesar.theme"' in read("theme.js")
    assert 'var THEME_KEY = "tesar.theme"' in read("app.js")
    assert "prefers-color-scheme: dark" in read("theme.js")
