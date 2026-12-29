"""Read the byline and article from a MatrAIx research post."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser


BLOCK_TAGS = {"aside", "blockquote", "br", "div", "figcaption", "h2", "h3", "h4", "li", "p", "section", "td", "th", "tr"}
BYLINE_DATE = re.compile(
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}"
)
IMAGE_SKIP = re.compile(r"(?:logo|icon|avatar|emoji|favicon|\.svg(?:$|\?))", re.I)


@dataclass(frozen=True)
class ResearchPost:
    title: str
    published_on: date
    body: str
    summary: str
    author: str
    cover: str = ""


class ResearchPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.byline = []
        self.body = []
        self.description = ""
        self.og_image = ""
        self.images = []
        self.in_title = False
        self.in_body = False
        self.byline_depth = 0
        self.in_byline_label = False
        self.hidden = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag == "meta" and attrs.get("name") == "description":
            self.description = attrs.get("content") or ""
        if tag == "meta" and (attrs.get("property") or attrs.get("name")) in ("og:image", "twitter:image"):
            content = (attrs.get("content") or "").strip()
            if content and not self.og_image:
                self.og_image = content
        if tag == "img" and self.in_body and not self.hidden:
            src = (attrs.get("src") or "").strip()
            if src and not src.startswith("data:") and not IMAGE_SKIP.search(src):
                self.images.append(src)
        if tag == "h1" and "blog-title" in classes:
            self.in_title = True
        if tag == "article" and "article" in classes:
            self.in_body = True
        if tag == "div" and (self.byline_depth or "blog-meta-item" in classes):
            self.byline_depth += 1
        if self.byline_depth and tag == "strong":
            self.byline.append([])
            self.in_byline_label = True
        if self.in_body and tag in {"script", "style", "svg"} and not self.hidden:
            self.hidden = tag
        if self.in_body and tag in BLOCK_TAGS and not self.hidden:
            self.body.append("\n")

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        if tag == "h1":
            self.in_title = False
        if tag == "article":
            self.in_body = False
        if tag == "div" and self.byline_depth:
            self.byline_depth -= 1
        if tag == "strong":
            self.in_byline_label = False
        if self.in_body and tag in BLOCK_TAGS and not self.hidden:
            self.body.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if self.in_byline_label:
            self.byline[-1].append(data)
        if self.in_body and not self.hidden:
            self.body.append(data)


def parse_research_post(html: str) -> ResearchPost | None:
    page = ResearchPage()
    page.feed(html)
    page.close()
    title = " ".join("".join(page.title).split())
    paragraphs = [" ".join(line.split()) for line in "".join(page.body).splitlines()]
    body = "\n\n".join(line for line in paragraphs if line)
    byline = [" ".join("".join(label).split()) for label in page.byline]
    dates = [label for label in byline if BYLINE_DATE.fullmatch(label)]
    if not title or not body or len(dates) != 1:
        return None
    try:
        published_on = datetime.strptime(dates[0], "%B %d, %Y").date()
    except ValueError:
        return None
    summary = " ".join(page.description.split())
    author = byline[0] if byline and not BYLINE_DATE.fullmatch(byline[0]) else ""
    cover = page.og_image or (page.images[0] if page.images else "")
    return ResearchPost(title, published_on, body, summary, author, cover)
