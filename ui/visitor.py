"""Tells the API which visitor is behind a UI request. The UI calls the API from its own container, so without this every visitor
would share one rate limit and one set of data. Both values are signed with the app secret, so nobody can claim to be someone else."""
import hashlib
import hmac
import re
import secrets

WORKSPACE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")


def _signed(kind: str, value: str, secret: str) -> dict[str, str]:
    if not value or not secret:
        return {}
    name = f"X-{kind.capitalize()}"
    return {name: value, f"{name}-Sig": hmac.new(secret.encode(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()}


def headers(address: str, secret: str, workspace: str = "") -> dict[str, str]:
    return {**_signed("visitor", address, secret), **_signed("workspace", workspace, secret)}


def address() -> str:
    """The visitor's address: Cloudflare's header when the app is behind the tunnel, else the connection itself."""
    import streamlit as st

    return st.context.headers.get("Cf-Connecting-Ip") or st.context.ip_address or ""


def workspace(params) -> str:
    """The visitor's private workspace: a random id kept in the page address (`?w=`), so that it survives a refresh."""
    if not WORKSPACE_RE.fullmatch(params.get("w", "")):
        params["w"] = secrets.token_urlsafe(16)
    return params["w"]
