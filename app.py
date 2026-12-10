"""Vercel's ASGI entrypoint for Evalfinity."""

from evalfinity.cloud import create_cloud_app

app = create_cloud_app()
