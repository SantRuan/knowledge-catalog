"""Aspects do conector Admin SDK Directory: quem é dono do asset e onde está na hierarquia."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from kc.aspects.registry import BOOL, NSTR, AspectType, obj, register

DIRECTORY_OWNERSHIP = AspectType(
    slug="directory.ownership",
    connector="directory",
    description="Dono do asset segundo o Directory: nome, cargo, time, OU, gestor e se ainda está ativo.",
    schema=obj(
        {
            "owner_email": NSTR,
            "owner_name": NSTR,
            "owner_title": NSTR,
            "owner_active": BOOL,
            "team_slug": NSTR,
            "team_name": NSTR,
            "org_unit_path": NSTR,
            "manager_email": NSTR,
        },
        ["owner_email", "owner_active"],
    ),
    embed=True,
    render=lambda d: (
        f"Dono: {d.get('owner_name') or d.get('owner_email') or 'desconhecido'}"
        + (f", {d['owner_title']}" if d.get("owner_title") else "")
        + (f", time {d['team_name']} ({d['org_unit_path']})" if d.get("team_name") else "")
        + ("" if d["owner_active"] else " — dono inativo/desligado")
    ),
)

register(DIRECTORY_OWNERSHIP)


def build(session: Session, owner_email: str | None) -> dict[str, dict]:
    from kc.models import Person, Team

    data = {"owner_email": owner_email, "owner_active": False}
    if owner_email:
        p = session.scalar(select(Person).where(Person.email == owner_email.lower()))
        if p is not None:
            t = session.get(Team, p.team_id) if p.team_id else None
            data.update(
                owner_name=p.name,
                owner_title=p.title or None,
                owner_active=bool(p.active),
                manager_email=p.manager_email,
                team_slug=t.slug if t else None,
                team_name=t.name if t else None,
                org_unit_path=t.org_unit_path if t else None,
            )
    return {DIRECTORY_OWNERSHIP.slug: data}
