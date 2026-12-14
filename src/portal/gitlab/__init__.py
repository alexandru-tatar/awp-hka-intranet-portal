"""Zugriff auf die GitLab-API für das Anlegen neuer Apps (HKA-177)."""

from .client import GitLabClient, GitLabError

__all__ = ["GitLabClient", "GitLabError"]
