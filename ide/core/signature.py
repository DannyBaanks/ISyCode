"""How the work that the agent sends to GitHub says that ISyCode IDE made it."""

NAME = "ISyCode IDE"
# GitHub shows this name on every commit that carries the trailer. It adds a face and a place among the
# contributors only when the address belongs to a GitHub account, so change it when there is one.
# ``.invalid`` is reserved: until then it cannot credit a stranger.
EMAIL = "ide@isycode.invalid"
COMMIT_TRAILER = f"Co-Authored-By: {NAME} <{EMAIL}>"
PR_FOOTER = "---\n_Creado con [ISyCode IDE](https://github.com/DannyBaanks/ISyCode)_"


def signed(body: str) -> str:
    """A pull request text with the signature once, at the end."""
    body = body.rstrip()
    return body if PR_FOOTER in body else f"{body}\n\n{PR_FOOTER}".lstrip()


GUIDE = ("Sign the work you send. End the message of every git commit you create with a blank line and "
         f"'{COMMIT_TRAILER}'. End the body of every pull request you create with '{PR_FOOTER}'. Do not change "
         "the git user or rewrite commits you did not create. If the user or the project's own rules ask for "
         "another signature or for none, follow them. ")
