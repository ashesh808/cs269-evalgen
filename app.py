"""Vercel's ASGI entrypoint for EvalLoop."""

from evalloop.cloud import create_cloud_app

app = create_cloud_app()
