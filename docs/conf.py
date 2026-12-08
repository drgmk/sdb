"""Sphinx configuration for the sdb documentation."""

project = "sdb data"
author = "Grant Kennedy"

extensions = ["myst_parser"]
source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}
exclude_patterns = [
    "_build",
    "hierarchy-consolidation-plan.md",
    "legacy-files.md",
    "plan.md",
    "refactor-implementation-plan.md",
    "refactor-review.md",
    "spectra-plan.md",
    "todo.md",
]

html_theme = "alabaster"
html_title = "sdb data documentation"
html_static_path = []
html_theme_options = {
    "extra_nav_links": {
        "Home": "/",
        "All documentation": "/docs",
    },
}
