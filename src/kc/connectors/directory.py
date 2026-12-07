"""Admin SDK Directory -> hierarquia de times (OUs), pessoas, gestores e grupos.

A hierarquia vem da estrutura de Unidades Organizacionais do Workspace, que o RH/TI
já mantém. Nenhum cadastro manual de times é necessário.
"""

from __future__ import annotations

from collections import defaultdict

from kc.connectors.base import DirectorySnapshot, PersonRecord, TeamRecord


def _paginate(call, key: str, **kw):
    token = None
    while True:
        resp = call(pageToken=token, **kw).execute()
        yield from resp.get(key, [])
        token = resp.get("nextPageToken")
        if not token:
            return


def read_directory(admin_api, customer: str = "my_customer") -> DirectorySnapshot:
    ous = admin_api.orgunits().list(customerId=customer, type="all").execute().get("organizationUnits", [])
    teams = [TeamRecord(org_unit_path=o["orgUnitPath"], name=o["name"]) for o in ous]

    member_groups: dict[str, list[str]] = defaultdict(list)
    for g in _paginate(admin_api.groups().list, "groups", customer=customer, maxResults=200):
        for m in _paginate(
            admin_api.members().list, "members", groupKey=g["email"], includeDerivedMembership=True
        ):
            if m.get("type") == "USER" and m.get("email"):
                member_groups[m["email"].lower()].append(g["email"].lower())

    people = []
    for u in _paginate(
        admin_api.users().list, "users", customer=customer, projection="full", maxResults=500
    ):
        if u.get("suspended"):
            continue
        email = u["primaryEmail"].lower()
        manager = next((r["value"] for r in u.get("relations", []) if r.get("type") == "manager"), None)
        orgs = u.get("organizations") or [{}]
        people.append(
            PersonRecord(
                email=email,
                name=u.get("name", {}).get("fullName", ""),
                org_unit_path=u.get("orgUnitPath", "/"),
                title=orgs[0].get("title", ""),
                manager_email=manager.lower() if manager else None,
                groups=member_groups.get(email, []),
            )
        )
    return DirectorySnapshot(teams=teams, people=people)
