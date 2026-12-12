"""Project profiles persisted in the database, seeded from ``projects/*.yaml``.

YAML files seed the database: a project found in YAML but not in the database is imported at
startup, unless a user deleted it from the dashboard. After that, the database is the source of
truth (edits made in the dashboard win over the YAML file).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select

from autoops.db import Database, KeyValue, ProjectRow
from autoops.profiles import ProfileRegistry, ProjectProfile, load_profile_file

log = logging.getLogger(__name__)
DELETED_KEY = "deleted_projects"


class ProjectExists(Exception):
    pass


class ProjectNotFound(Exception):
    pass


def _to_row_data(profile: ProjectProfile) -> dict[str, Any]:
    data = profile.model_dump(mode="json", exclude={"enabled", "mode_override"})
    if profile.repository is not None:
        data["repository"].pop("token_set", None)
        if profile.repository.token:
            data["repository"]["token"] = profile.repository.token
    for name, svc in profile.services.items():
        if svc.deploy is not None:
            data["services"][name]["deploy"].pop("webhook_token_set", None)
            if svc.deploy.webhook_token:
                data["services"][name]["deploy"]["webhook_token"] = svc.deploy.webhook_token
    return data


def _from_row(row: ProjectRow) -> ProjectProfile:
    return ProjectProfile.model_validate(
        {**row.data, "enabled": row.enabled, "mode_override": row.mode_override}
    )


class ProjectStore:
    def __init__(self, db: Database, projects_dir: Path):
        self.db = db
        self.projects_dir = projects_dir
        self.registry = ProfileRegistry()

    async def load(self) -> ProfileRegistry:
        await self._seed()
        await self.refresh()
        return self.registry

    async def refresh(self) -> None:
        async with self.db.session() as session:
            rows = (await session.execute(select(ProjectRow).order_by(ProjectRow.name))).scalars()
            profiles: dict[str, ProjectProfile] = {}
            for row in rows:
                try:
                    profiles[row.name] = _from_row(row)
                except ValueError as exc:
                    log.error("stored project %s is invalid: %s", row.name, exc)
        self.registry.profiles = profiles

    async def _seed(self) -> None:
        if not self.projects_dir.is_dir():
            return
        async with self.db.session() as session:
            deleted_row = await session.get(KeyValue, DELETED_KEY)
            deleted = set(deleted_row.value or []) if deleted_row else set()
            existing = set((await session.execute(select(ProjectRow.name))).scalars())
            for file in sorted(
                [*self.projects_dir.glob("*.yaml"), *self.projects_dir.glob("*.yml")]
            ):
                try:
                    profile = load_profile_file(file)
                except ValueError as exc:
                    log.error("%s", exc)
                    continue
                if profile.project in existing or profile.project in deleted:
                    continue
                session.add(
                    ProjectRow(
                        name=profile.project,
                        data=_to_row_data(profile),
                        enabled=profile.enabled,
                        mode_override=profile.mode_override,
                    )
                )
                existing.add(profile.project)
                log.info("seeded project %s from %s", profile.project, file)
            await session.commit()

    def list(self) -> list[ProjectProfile]:
        return list(self.registry.profiles.values())

    def get(self, name: str) -> ProjectProfile | None:
        return self.registry.get(name)

    async def create(self, profile: ProjectProfile) -> ProjectProfile:
        async with self.db.session() as session:
            if await session.get(ProjectRow, profile.project) is not None:
                raise ProjectExists(profile.project)
            session.add(
                ProjectRow(
                    name=profile.project,
                    data=_to_row_data(profile),
                    enabled=profile.enabled,
                    mode_override=profile.mode_override,
                )
            )
            await self._undelete(session, profile.project)
            await session.commit()
        await self.refresh()
        return self.registry.profiles[profile.project]

    async def replace(self, name: str, profile: ProjectProfile) -> ProjectProfile:
        async with self.db.session() as session:
            row = await session.get(ProjectRow, name)
            if row is None:
                raise ProjectNotFound(name)
            old = _from_row(row)
            # write-only repository token: omitted keeps, empty string clears
            if (
                profile.repository is not None
                and profile.repository.token is None
                and old.repository is not None
                and old.repository.token
            ):
                profile.repository.token = old.repository.token
            if profile.repository is not None and profile.repository.token == "":
                profile.repository.token = None
            # write-only deploy webhook token (per service): omitted keeps, "" clears
            for sname, svc in profile.services.items():
                if svc.deploy is None:
                    continue
                if svc.deploy.webhook_token == "":
                    svc.deploy.webhook_token = None
                elif svc.deploy.webhook_token is None:
                    prev = old.services.get(sname)
                    if prev is not None and prev.deploy is not None:
                        svc.deploy.webhook_token = prev.deploy.webhook_token
            if profile.project != name:
                if await session.get(ProjectRow, profile.project) is not None:
                    raise ProjectExists(profile.project)
                await session.delete(row)
                await session.flush()
                row = ProjectRow(name=profile.project)
                session.add(row)
            row.data = _to_row_data(profile)
            row.enabled = profile.enabled
            row.mode_override = profile.mode_override
            await session.commit()
        await self.refresh()
        return self.registry.profiles[profile.project]

    async def delete(self, name: str) -> None:
        async with self.db.session() as session:
            row = await session.get(ProjectRow, name)
            if row is None:
                raise ProjectNotFound(name)
            await session.delete(row)
            deleted_row = await session.get(KeyValue, DELETED_KEY)
            deleted = set(deleted_row.value or []) if deleted_row else set()
            deleted.add(name)
            if deleted_row is None:
                session.add(KeyValue(key=DELETED_KEY, value=sorted(deleted)))
            else:
                deleted_row.value = sorted(deleted)
            await session.commit()
        await self.refresh()

    async def _undelete(self, session: Any, name: str) -> None:
        deleted_row = await session.get(KeyValue, DELETED_KEY)
        if deleted_row and name in (deleted_row.value or []):
            deleted_row.value = [n for n in deleted_row.value if n != name]
