"""Tells the API which visitor is behind a UI request. The UI calls the API from its own container, so without this every visitor
would share one rate limit. The address is signed with the app secret, so nobody can claim to be someone else."""
import hashlib
import hmac


def headers(address: str, secret: str) -> dict[str, str]:
    if not address or not secret:
        return {}
    return {"X-Visitor": address, "X-Visitor-Sig": hmac.new(secret.encode(), f"visitor:{address}".encode(), hashlib.sha256).hexdigest()}


def address() -> str:
    """The visitor's address: Cloudflare's header when the app is behind the tunnel, else the connection itself."""
    import streamlit as st

    return st.context.headers.get("Cf-Connecting-Ip") or st.context.ip_address or ""
