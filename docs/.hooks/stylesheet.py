"""Give returning readers a new stylesheet URL whenever the header CSS changes."""

from hashlib import sha256
from pathlib import Path


def on_config(config):
    stylesheet = "assets/stylesheets/extra.css"
    for index, url in enumerate(config.extra_css):
        if url.partition("?")[0] == stylesheet:
            digest = sha256((Path(config.docs_dir) / stylesheet).read_bytes()).hexdigest()
            config.extra_css[index] = f"{stylesheet}?v={digest[:12]}"
