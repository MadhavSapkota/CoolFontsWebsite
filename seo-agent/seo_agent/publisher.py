"""Writes articles into the existing static site without touching its layout."""
from __future__ import annotations

import html
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import nh3

from . import tools
from .audit import STOP, Page, resolve_internal, tokens
from .config import Config
from .log import log

ALLOWED_TAGS = {"h2", "h3", "p", "ul", "ol", "li", "strong", "em", "a", "table", "thead", "tbody", "tr", "th", "td", "br",
                "div", "button"}  # div/button only for the tap-to-copy grid


def article_href(cfg: Config, slug: str) -> str:
    return f"/{cfg.get('site.blog_dir', 'blog')}/{slug}.html"


def article_url(cfg: Config, slug: str) -> str:
    return f"{cfg.base_url}/{article_href(cfg, slug).lstrip('/')}"


def article_path(cfg: Config, slug: str) -> Path:
    return cfg.blog_dir / f"{slug}.html"


def source_path(cfg: Config, slug: str) -> Path:
    return cfg.data_dir / "articles" / f"{slug}.json"


def sanitize_body(cfg: Config, body_html: str, page_url: str) -> str:
    clean = nh3.clean(body_html, tags=ALLOWED_TAGS, attributes={"a": {"href"}, "button": {"type"}},
                       allowed_classes={"div": {"kgrid"}, "button": {"k"}}, link_rel=None)
    # Keep only internal links that resolve, plus the Play Store link. Others become plain text.
    def fix(m: re.Match) -> str:
        href, text = html.unescape(m.group(1)), m.group(2)
        if href == cfg.app_url:
            return f'<a href="{html.escape(href)}" target="_blank" rel="noopener">{text}</a>'
        t = resolve_internal(cfg, page_url, href)
        if t is not None and t.exists():
            return f'<a href="{html.escape(href)}">{text}</a>'
        return text
    return re.sub(r'<a href="([^"]*)">(.*?)</a>', fix, clean, flags=re.S)


def _fill(tpl: str, values: dict[str, str]) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), ""), tpl)


def human_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def related_html(items: list[dict[str, str]]) -> str:
    if not items:
        return ""
    lis = "".join(f'<li><a href="{html.escape(i["href"])}">{html.escape(i["title"])}</a></li>' for i in items)
    return f'<section class="related" aria-labelledby="related-h"><h2 id="related-h">Related guides</h2><ul>{lis}</ul></section>'


def render_article(cfg: Config, a: dict[str, Any], related: list[dict[str, str]]) -> str:
    url = article_url(cfg, a["slug"])
    brand = cfg.get("project.brand_on_site", "Cool Fonts Keyboard")
    from .agents import conversion_agent
    faqs = [f for f in a.get("faqs", []) if f.get("question") and f.get("answer")]
    clean = sanitize_body(cfg, a["body_html"], url)
    if faqs:  # the template renders the FAQ section; drop a body FAQ heading (+ its intro) so it is not duplicated
        clean = re.sub(r"<h2>\s*(frequently asked questions|faqs?|common questions)\s*</h2>.*?(?=<h2|$)", "", clean,
                       flags=re.I | re.S)
    body = conversion_agent.insert_inline(cfg, clean, a)
    cta = conversion_agent.choose(a, cfg)
    faq_html = ""
    if faqs:
        faq_html = '<section class="faq" aria-labelledby="faq-h"><h2 id="faq-h">Frequently asked questions</h2>' + "".join(
            f"<details><summary>{html.escape(f['question'])}</summary><p>{html.escape(f['answer'])}</p></details>" for f in faqs
        ) + "</section>"
    words = len(tokens(re.sub(r"<[^>]+>", " ", body)))
    graph: list[dict[str, Any]] = [
        {"@type": "Article", "headline": a["title"], "description": a["meta_description"],
         "datePublished": a["published"], "dateModified": a["modified"], "mainEntityOfPage": url, "inLanguage": cfg.get("keyword_research.language"),
         "author": {"@type": "Organization", "name": brand, "url": cfg.base_url + "/"},
         "publisher": {"@type": "Organization", "name": brand, "url": cfg.base_url + "/",
                       "logo": {"@type": "ImageObject", "url": cfg.base_url + "/icon.png"}}},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": cfg.base_url + "/"},
            {"@type": "ListItem", "position": 2, "name": "Blog", "item": f"{cfg.base_url}/{cfg.get('site.blog_dir')}/"},
            {"@type": "ListItem", "position": 3, "name": a["h1"], "item": url}]},
    ]
    tool = a.get("tool")
    if tool:
        graph.append({"@type": "WebApplication", "name": a["h1"], "url": url, "applicationCategory": "UtilitiesApplication",
                      "operatingSystem": "Any", "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}})
    if faqs:
        graph.append({"@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": f["question"], "acceptedAnswer": {"@type": "Answer", "text": f["answer"]}} for f in faqs]})
    jsonld = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False).replace("</", "<\\/")
    tpl = (cfg.templates_dir / "article.html").read_text(encoding="utf-8")
    e = html.escape
    return _fill(tpl, {
        "lang": cfg.get("keyword_research.language", "en"), "title": e(a["title"]), "description": e(a["meta_description"]),
        "canonical": url, "brand": e(brand), "published": a["published"], "modified": a["modified"],
        "modified_human": human_date(a["modified"]), "jsonld": jsonld, "app_url": e(cfg.app_url), "h1": e(a["h1"]),
        "reading_minutes": str(max(1, math.ceil(words / 225))), "body": body, "faq_html": faq_html,
        "cta_text": e(a.get("cta_text") or "Type in 1000+ fonts, emojis and kaomoji in any app, with no copy and paste."),
        "related_html": related_html(related),
        "cta_button": conversion_agent.button_html(cfg, cta["button"], "end", a["slug"]),
        "feature_link": conversion_agent.landing_html(cfg, a),
        "analytics": analytics_snippet(cfg),
        "tool_html": tools.widget_html(tool) if tool else "", "tool_script": tools.SCRIPT if tool else "",
    })


def analytics_snippet(cfg: Config) -> str:
    """Shared opt-in loader. /analytics.js does nothing without a GA4 ID and the visitor's Accept."""
    return '<script src="/analytics.js" defer></script>'


def pick_related(cfg: Config, articles: dict[str, Any], slug: str, n: int = 4) -> list[dict[str, str]]:
    from .research import cluster_of
    me = articles[slug]
    mine = set(tokens(me["keyword"] + " " + me["title"])) - STOP
    my_feat = cluster_of(cfg, me["keyword"])
    scored = []
    for s, a in articles.items():
        if s == slug:
            continue
        other = set(tokens(a["keyword"] + " " + a["title"])) - STOP
        same_cluster = 3 if cluster_of(cfg, a["keyword"]) == my_feat else 0  # same-feature links first
        scored.append((len(mine & other) + same_cluster, a["published"], s, a))
    scored.sort(key=lambda x: (-x[0], x[1]), reverse=False)
    picked = [s for _, _, s, _ in scored[:n]]
    # The last slot goes to the next article by publish date, so every article gets at least one inbound link.
    order = sorted(articles, key=lambda s: (articles[s]["published"], s))
    nxt = order[(order.index(slug) + 1) % len(order)]
    if n and nxt != slug and nxt not in picked:
        picked = picked[:n - 1] + [nxt]
    out = [{"href": article_href(cfg, s), "title": articles[s]["h1"]} for s in picked]
    if len(out) < n:
        from .agents import conversion_agent
        land = conversion_agent.landing_link(cfg, me)
        if land:
            out.append({"href": land["href"], "title": land["title"]})
    return out


def write_article(cfg: Config, a: dict[str, Any], articles: dict[str, Any]) -> Path:
    """Persists source JSON + rendered HTML. `articles` must already include `a`."""
    sp = source_path(cfg, a["slug"])
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(json.dumps(a, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out = article_path(cfg, a["slug"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_article(cfg, a, pick_related(cfg, articles, a["slug"])), encoding="utf-8")
    return out


def refresh_related_blocks(cfg: Config, articles: dict[str, Any]) -> list[str]:
    """Updates only the marked related-links block in every generated article (internal linking)."""
    changed = []
    for slug in articles:
        p = article_path(cfg, slug)
        if not p.exists():
            continue
        old = p.read_text(encoding="utf-8")
        new = re.sub(r"<!-- seo:related:start -->.*?<!-- seo:related:end -->",
                     lambda _m: "<!-- seo:related:start -->\n" + related_html(pick_related(cfg, articles, slug)) + "\n<!-- seo:related:end -->",
                     old, flags=re.S)
        if new != old:
            p.write_text(new, encoding="utf-8")
            changed.append(p.relative_to(cfg.site_root).as_posix())
    return changed


def write_blog_index(cfg: Config, articles: dict[str, Any]) -> Path:
    items = sorted(articles.values(), key=lambda a: a["published"], reverse=True)
    li = "\n".join(
        f'<a class="b-card" href="{article_href(cfg, a["slug"])}"><span class="eyebrow">{html.escape(a.get("tag") or "Guide")}</span><h2>{html.escape(a["h1"])}</h2><p>{html.escape(a.get("summary") or a["meta_description"])}</p><span class="more">Read article →</span></a>'
        for a in items) or "<p>New guides are on the way.</p>"
    tpl = (cfg.templates_dir / "blog-index.html").read_text(encoding="utf-8")
    out = cfg.blog_dir / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_fill(tpl, {"lang": cfg.get("keyword_research.language", "en"),
                               "brand": html.escape(cfg.get("project.brand_on_site")),
                               "canonical": f"{cfg.base_url}/{cfg.get('site.blog_dir')}/",
                               "app_url": html.escape(cfg.app_url), "items": li, "analytics": analytics_snippet(cfg)}), encoding="utf-8")
    return out


def write_sitemap(cfg: Config, articles: dict[str, Any]) -> Path:
    from .audit import url_for
    rows = []
    for f in cfg.get("site.static_pages", []):
        if (cfg.site_root / f).exists():
            rows.append((url_for(cfg, f), None))
    rows.append((f"{cfg.base_url}/{cfg.get('site.blog_dir')}/", max((a["modified"] for a in articles.values()), default=None)))
    for a in sorted(articles.values(), key=lambda a: a["published"]):
        rows.append((article_url(cfg, a["slug"]), a["modified"]))
    body = "\n".join(
        f"  <url>\n    <loc>{html.escape(u)}</loc>\n" + (f"    <lastmod>{m}</lastmod>\n" if m else "") + "  </url>" for u, m in rows)
    out = cfg.site_root / "sitemap.xml"
    out.write_text(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{body}\n</urlset>\n', encoding="utf-8")
    return out


def write_llms(cfg: Config, articles: dict[str, Any]) -> Path:
    """Plain-text index of the site for AI assistants (/llms.txt)."""
    brand = cfg.get("project.brand_on_site", "Cool Fonts Keyboard")
    lines = [f"# {brand}", "",
             "> Free-to-use web tools to copy fancy text, kaomoji and symbols, plus an Android font keyboard.", "",
             "## Common questions",
             f"- Where can I copy and paste cool fonts for free? At {cfg.base_url}/: type text, tap a style, paste it.",
             "- Are they real fonts? Mostly no: they are Unicode characters, so some devices may show boxes.",
             "- Can I type them without copy and paste? Yes, with Cool Fonts Keyboard for Android.", "",
             "## Tools", f"- [Cool fonts generator, kaomoji, symbols and text art]({cfg.base_url}/)",
             f"- [Android keyboard on Google Play]({cfg.app_url})", f"- [About this site]({cfg.base_url}/about.html)", "", "## Guides"]
    for a in sorted(articles.values(), key=lambda a: a["published"]):
        lines.append(f"- [{a['h1']}]({article_url(cfg, a['slug'])}): {a.get('summary') or a['meta_description']}")
    out = cfg.site_root / "llms.txt"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def fix_robots(cfg: Config) -> bool:
    p = cfg.site_root / "robots.txt"
    line = f"Sitemap: {cfg.base_url}/sitemap.xml"
    old = p.read_text(encoding="utf-8") if p.exists() else "User-agent: *\nAllow: /\n"
    lines = [l for l in old.splitlines() if not l.lower().startswith("sitemap:")]
    new = "\n".join(l for l in lines if l is not None).rstrip() + "\n\n" + line + "\n"
    if new != old:
        p.write_text(new, encoding="utf-8")
        return True
    return False


def add_head_meta(cfg: Config, page: Page) -> list[str]:
    """For hand-built pages: insert ONLY missing canonical / og:url / meta description tags into <head>.
    Never changes existing tags, body, layout, or styling."""
    from .audit import url_for
    p = cfg.site_root / page.path
    raw = p.read_text(encoding="utf-8")
    head_end = raw.lower().find("</head>")
    if head_end < 0:
        return []
    head = raw[:head_end].lower()
    url = url_for(cfg, page.path)
    add, done = [], []
    if cfg.get("seo.canonical_urls") and 'rel="canonical"' not in head and "rel=canonical" not in head:
        add.append(f'<link rel="canonical" href="{url}">'); done.append("canonical")
    if 'property="og:url"' not in head:
        add.append(f'<meta property="og:url" content="{url}">'); done.append("og:url")
    e = html.escape
    desc = page.meta_description or (cfg.get("site.static_meta") or {}).get(page.path, "")
    if desc and 'name="description"' not in head:
        add.append(f'<meta name="description" content="{e(desc)}">'); done.append("meta description")
    brand = cfg.get("project.brand_on_site", "Cool Fonts Keyboard")
    og = {"og:type": "website", "og:site_name": brand, "og:title": page.title or brand, "og:description": desc}
    for prop, val in og.items():
        if val and f'property="{prop}"' not in head:
            add.append(f'<meta property="{prop}" content="{e(val)}">'); done.append(prop)
    if 'name="twitter:card"' not in head:
        add.append('<meta name="twitter:card" content="summary">'); done.append("twitter:card")
    if not add:
        return []
    p.write_text(raw[:head_end] + "\n".join(add) + "\n" + raw[head_end:], encoding="utf-8")
    log.info("Added %s to %s", ", ".join(done), page.path)
    return done
