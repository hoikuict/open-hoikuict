"""Version site assets and include the same visitor counter on static and MkDocs pages."""

import hashlib
from pathlib import Path
import re

from mkdocs.config.defaults import MkDocsConfig
from mkdocs.exceptions import PluginError
from mkdocs.structure.files import File, Files


def on_files(files: Files, config: MkDocsConfig, **kwargs) -> Files:
    source = files.get_file_from_path("stylesheets/extra.css")
    if source is None:
        raise PluginError("Documentation stylesheet stylesheets/extra.css is missing")

    content = source.content_bytes
    digest = hashlib.sha256(content).hexdigest()[:12]
    versioned_path = f"stylesheets/extra.{digest}.css"
    files.append(File.generated(config, versioned_path, content=content))

    # Also replace the previous build's URL when mkdocs serve reuses the config.
    config.extra_css = [
        versioned_path
        if re.fullmatch(r"stylesheets/extra(?:\.[0-9a-f]{12})?\.css", path)
        else path
        for path in config.extra_css
    ]
    return files


def on_post_build(config: MkDocsConfig, **kwargs) -> None:
    # The illustrated guides contain standalone HTML outside both MkDocs templates.
    # Update build output only. Local manuals never report visits.
    site = Path(config.site_dir)
    asset = "assets/hp-count.js"
    digest = hashlib.sha256((site / asset).read_bytes()).hexdigest()[:12]
    for page in site.rglob("*.html"):
        if page == site / "404.html":
            continue
        content = page.read_bytes()
        if b"</head>" not in content:
            continue
        prefix = "../" * len(page.parent.relative_to(site).parts)
        script = f'<script src="{prefix}{asset}?v={digest}" defer></script>'.encode()
        # A dirty rebuild may contain the previous version of the same script.
        content = re.sub(rb'<script src="(?:\.\./)*assets/hp-count\.js\?v=[a-f0-9]+" defer></script>', b"", content)
        page.write_bytes(content.replace(b"</head>", script + b"</head>", 1))
