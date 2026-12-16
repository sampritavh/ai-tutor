"""The Jinja templates, shared by every group of routes."""

import json
from pathlib import Path

from fastapi.templating import Jinja2Templates

from . import render

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["md"] = render.markdown
templates.env.filters["mdinline"] = render.inline
templates.env.filters["fromjson"] = json.loads
