"""Extract local, script-free articles from an explicitly supplied MkDocs build.

Usage: python tools/build_local_manual.py --site PATH --output docs/manual-local
Requires the documentation tooling (lxml), not an application dependency.
"""
import argparse
from html import escape
import json
from pathlib import Path, PureWindowsPath
import shutil
from urllib.parse import unquote, urljoin, urlsplit

from lxml import html


STYLE = """body{margin:0;background:#f8fafc;color:#243247;font:16px/1.8 system-ui,sans-serif;overflow-wrap:anywhere}header{padding:14px 24px;border-bottom:1px solid #dce3ed;background:white;display:flex;gap:22px;flex-wrap:wrap}main{max-width:1050px;margin:24px auto;padding:24px;background:white;border:1px solid #e2e8f0;border-radius:12px}h1{font-size:28px}h2{font-size:23px;margin-top:32px}h3{font-size:20px}a{color:#4338ca}table{border-collapse:collapse;width:100%;display:block;overflow:auto}th,td{border:1px solid #dce3ed;padding:8px 12px;text-align:left}img{max-width:100%;height:auto}pre{overflow:auto;background:#f1f5f9;padding:12px}.admonition{padding:12px;background:#eef2ff;border-radius:8px}.admonition-title{font-weight:700}.headerlink{display:none}@media(max-width:600px){main{margin:12px;padding:16px}header{padding:12px}h1{font-size:24px}}"""


def build(site: Path, output: Path) -> dict:
    site, output = site.resolve(), output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Use an empty output directory to avoid retaining stale articles")
    pages = {}
    for path in sorted(site.rglob("*.html")):
        tree = html.fromstring(path.read_text(encoding="utf-8"))
        articles = tree.xpath('//article[contains(@class,"md-content__inner")]')
        if articles:
            pages[path.relative_to(site).as_posix()] = articles[0]

    assets, text_references = set(), 0
    for name, article in pages.items():
        base = "https://manual.invalid/" + name.removesuffix("index.html")
        for node in article.xpath(".//script | .//iframe | .//object | .//embed"):
            node.drop_tree()
        # Historical mock references can include an author's local profile path.
        for node in article.xpath(".//code[not(*)]"):
            path = PureWindowsPath(node.text or "")
            if path.is_absolute() and len(path.parts) > 3 and path.parts[1].casefold() == "users":
                node.text = path.name
        for node in article.iter():
            for attribute in list(node.attrib):
                if attribute.lower().startswith("on"):
                    del node.attrib[attribute]
        for node in article.xpath(".//*[@href] | .//*[@src]"):
            attribute = "href" if "href" in node.attrib else "src"
            value = node.get(attribute)
            parsed = urlsplit(value)
            if attribute == "src" and value.startswith("data:image/"):
                continue
            if parsed.scheme or parsed.netloc:
                if node.tag == "a":
                    node.drop_tag()
                    text_references += 1
                    continue
                raise ValueError(f"External asset in {name}: {value}")
            if value.startswith("#"):
                continue
            target = urlsplit(urljoin(base, value))
            relative = unquote(target.path).lstrip("/")
            suffix = ("?" + target.query if target.query else "") + ("#" + target.fragment if target.fragment else "")
            if relative.startswith("manual-guide-preview/"):
                node.set(attribute, "/" + relative + suffix)
                continue
            file = (site / relative).resolve()
            if not file.is_relative_to(site):
                raise ValueError(f"Escaping reference in {name}: {value}")
            if file.is_dir():
                file = file / "index.html"
            key = file.relative_to(site).as_posix()
            is_asset = file.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg", ".webp"}
            if key in pages or (is_asset and file.is_file()):
                node.set(attribute, "/manual/" + relative + suffix)
                if key not in pages:
                    assets.add(key)
            elif node.tag == "a":
                # Source code / unpublished development notes remain readable references.
                node.drop_tag()
                text_references += 1
            else:
                raise ValueError(f"Missing asset in {name}: {value}")
        title = article.xpath("string(.//h1[1])").replace("¶", "").strip()
        body = html.tostring(article, encoding="unicode")
        markup = ('<!doctype html><html lang="ja"><head><meta charset="utf-8">'
                  '<meta name="viewport" content="width=device-width, initial-scale=1">'
                  f'<title>{escape(title)} | マニュアル</title>'
                  '<link rel="stylesheet" href="/manual/manual.css"></head><body>'
                  '<header><strong>マニュアル</strong><a href="/manual/manual-index/">業務別の目次</a>'
                  '<a href="/manual-guide-preview/">スクショマニュアル</a><a href="/">業務画面へ</a>'
                  f'</header><main>{body}</main></body></html>')
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        markup = "\n".join(line.rstrip() for line in markup.splitlines()) + "\n"
        destination.write_text(markup, encoding="utf-8", newline="\n")
    for asset in sorted(assets):
        destination = output / asset
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(site / asset, destination)
    (output / "manual.css").write_text(STYLE + "\n", encoding="utf-8")
    return {"pages": len(pages), "assets": len(assets), "text_only_references": text_references}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.site, args.output)))
