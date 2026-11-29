"""Cross-cutting error types.

``NotFound`` marks "this row doesn't exist **in this company**". Services raise it (via
``JobNotFound`` / ``FleetNotFound``) for missing rows and for other tenants' rows alike, so
the API can answer 404 without becoming an existence oracle.
"""


class NotFound(Exception):  # noqa: N818 - reads naturally as "raise NotFound"
    """The requested row doesn't exist in the actor's company (or isn't visible to them)."""
