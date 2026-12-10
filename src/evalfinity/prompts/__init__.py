"""
Renders the jinja prompt templates that sit next to this module
"""

from jinja2 import Environment, PackageLoader, StrictUndefined

ENV = Environment(
    loader=PackageLoader("evalfinity", "prompts"),
    undefined=StrictUndefined,
    keep_trailing_newline=False,
    autoescape=False,
)


def render(name: str, **values: object) -> str:
    """
    Fills one template

    Args:
        name: The template file name without the .jinja suffix.
        values: The template variables.

    Returns:
        The rendered prompt, stripped of surrounding whitespace.
    """
    return ENV.get_template(f"{name}.jinja").render(**values).strip()
