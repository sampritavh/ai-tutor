"""Markdown to safe HTML. Raw HTML is never passed through; math is left for KaTeX."""

from markdown_it import MarkdownIt
from mdit_py_plugins.dollarmath import dollarmath_plugin
from markupsafe import Markup, escape

_md = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table").use(
    dollarmath_plugin,
    allow_space=True,
    allow_digits=True,
    double_inline=True,
    renderer=lambda content, opts: str(escape(content)),
)
# dollarmath renders spans/divs with class "math inline" / "math block"; KaTeX picks those up client-side.


def markdown(text: str) -> Markup:
    return Markup(_md.render(text))


def inline(text: str) -> Markup:
    """One line of markdown (a multiple-choice option): maths rendered, no surrounding paragraph."""
    return Markup(_md.renderInline(text))
