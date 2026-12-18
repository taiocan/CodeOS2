"""Portable rendering, plus an HTTP sandbox when served by the application."""
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
POLICY = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
          "base-uri 'none'; form-action 'none'; frame-src 'none'; object-src 'none'")
ARTICLE_CSP = POLICY + "; sandbox; frame-ancestors 'none'"

# Only passive markup survives. In particular, CSP alone doesn't handle refresh,
# preconnect, DNS hints or external navigation via SVG animation.
TAGS = set("""
html head title style body header footer main article aside section nav address
h1 h2 h3 h4 h5 h6 div span p strong em i b s small sup sub a u abbr dfn mark
blockquote q cite code kbd pre samp var time data br wbr hr bdi bdo del ins
ul ol li dl dt dd figure figcaption img table caption colgroup col thead tbody
tfoot tr th td details summary ruby rp rt
svg g defs symbol use path line polyline polygon rect circle ellipse text tspan
desc clippath mask lineargradient radialgradient stop pattern marker
""".split())
ATTRS = set("""
class id title lang dir role style tabindex hidden open datetime value start reversed
colspan rowspan scope headers span width height alt
xmlns viewbox preserveaspectratio x y x1 y1 x2 y2 dx dy r rx ry cx cy fx fy d points
fill fill-opacity fill-rule stroke stroke-width stroke-linecap stroke-linejoin
stroke-opacity stroke-dasharray stroke-dashoffset opacity transform vector-effect
text-anchor dominant-baseline font-size font-weight font-style font-family letter-spacing
clip-path clip-rule mask offset stop-color stop-opacity gradientunits gradienttransform
patternunits patterntransform markerwidth markerheight marker-end marker-start refx refy orient
""".split())


# Also remove ordinary CSS dependencies for readers opening the file from disk.
# This is a portability pass. The HTTP CSP enforces the resource boundary.
def local_css(css):
    css = re.sub(r"@import\b[^;{}]*(?:;|$)", "", css, flags=re.I)

    def keep_fragment(match):
        if re.fullmatch(r"""\s*['"]?#[\w.-]+['"]?\s*""", match[1]):
            return match[0]
        return "none"

    return re.sub(r"url\(([^)]*)\)", keep_fragment, css, flags=re.I)


class PassiveHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.heading = []
        self.in_heading = self.in_style = self.in_script = False
        self.language = "en"

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
        if tag not in TAGS:
            return
        if tag == "h1" and not self.heading:
            self.in_heading = True
        if tag == "style":
            self.in_style = True
        out = ["<" + tag]
        for key, value in attrs:
            value = value or ""
            if key == "lang" and tag in ("article", "html"):
                self.language = value
            if key in ("href", "xlink:href"):
                if not (tag in ("use", "a") and value.startswith("#") or
                        tag == "a" and re.match(r"https?://[^/\s]", value, re.I)):
                    continue
            elif key == "src" and tag == "img":
                if not re.match(r"data:image/(?:png|jpeg|gif|webp|avif);base64,", value, re.I):
                    continue
            elif key not in ATTRS and not key.startswith(("aria-", "data-")):
                continue
            if not re.fullmatch(r"[a-z0-9:-]+", key):
                continue
            if key in ("style", "fill", "stroke", "clip-path", "mask", "marker-end", "marker-start"):
                value = local_css(value)
            out.append(f' {key}="{escape(value)}"')
        self.parts.append("".join(out) + ">")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
        if tag == "h1":
            self.in_heading = False
        if tag == "style":
            self.in_style = False
        if tag in TAGS and tag not in ("br", "hr", "wbr", "col", "img"):
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if self.in_script:
            return
        if self.in_heading:
            self.heading.append(data)
        # A literal '<' must never terminate a raw-text style in the browser.
        self.parts.append(local_css(data).replace("<", r"\3c ") if self.in_style else escape(data, quote=False))


def render(raw, *, standalone=False):
    doc = PassiveHTML()
    doc.feed(raw)
    doc.close()
    content = "".join(doc.parts)
    if not content.strip():
        raise ValueError("No article content")
    meta = ('<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">'
            '<meta name="referrer" content="no-referrer">')
    if standalone:
        # Put the policy ahead of even the first model-authored style.
        start = re.match(r"\s*(<html(?: [^>]*)?>)?\s*(<head(?: [^>]*)?>)?", content)
        return ("<!doctype html>" + (start[1] or "<html>") + (start[2] or "<head>")
                + meta + content[start.end():])
    title = "".join(doc.heading).strip()
    if not title or "</article>" not in content:
        raise ValueError("Incomplete article")
    template = (ROOT / "template.html").read_text(encoding="utf-8")
    fields = {"META": meta, "LANG": escape(doc.language), "TITLE": escape(title), "STORY": content}
    return re.sub(r"<!--(META|LANG|TITLE|STORY)-->", lambda m: fields[m[1]], template)
