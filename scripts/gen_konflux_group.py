#!/usr/bin/env python3
"""Generate the konflux group's resolver inputs, into agent-plugins.

Writes into the ownership skill's own references/ directory, beside the
reference files it already publishes, so the generated views stay with
the data they derive from and epic-creator holds no copy.

Derives epic-creator's group data from the Konflux team's own maintained
ownership skill (konflux-ci/agent-plugins, skills/red-hat-konflux-teams):

    data/repo-owners.yaml   org/repo -> [{team, clarification}]
    data/teams/<team>.yaml  name, jira_project, jira_components, description

Outputs, written into the checkout's own references/ directory:

    component-map.json          repository key -> org/name (repository_data)
    repositories.yaml           approved repository keys (inventory)
    component-repositories.yaml KONFLUX component -> repository keys (mapping)
    repository-projects.yaml    repository key -> submission project

Usage:
    python3 -I gen_konflux_group.py <agent-plugins-checkout>
"""
import json
import pathlib
import sys
from collections import defaultdict

import yaml

# The group's repository universe. repo-owners.yaml also covers conforma and
# hermetoproject; those are out of scope for this group and would collide on
# bare repository keys (conforma/e2e-tests vs konflux-ci/e2e-tests).
ORGS = ("konflux-ci",)

# Repository keys must match the mapping schema's
# ^[A-Za-z0-9][A-Za-z0-9._-]*$ — dot-prefixed meta repos (.github, .fullsend)
# are not components and are excluded.
def _usable(name):
    return name[:1].isalnum()


def main():
    skill = pathlib.Path(sys.argv[1]) / "skills" / "red-hat-konflux-teams"
    src = skill / "data"
    out = skill / "references"
    out.mkdir(parents=True, exist_ok=True)

    owners = yaml.safe_load((src / "repo-owners.yaml").read_text()) or {}

    teams = {}
    for f in sorted((src / "teams").glob("*.yaml")):
        teams[f.stem] = yaml.safe_load(f.read_text()) or {}

    components = {}
    key_source = {}
    collisions = []
    repo_team = {}

    for slug, entries in owners.items():
        if "/" not in slug:
            continue
        org, _, name = slug.partition("/")
        if org not in ORGS or not _usable(name):
            continue
        key = name
        if key in key_source:
            collisions.append((key, key_source[key], slug))
            continue
        key_source[key] = slug
        components[key] = {
            "key": key,
            "repo_org": org,
            "repo_name": name,
            "lineage": [slug],
        }
        first = (entries or [{}])[0] or {}
        if first.get("team"):
            repo_team[key] = first["team"]

    # repository_data: keys resolve to namespace/name through lineage.
    (out / "component-map.json").write_text(json.dumps(
        {"meta": {"source": "konflux-ci/agent-plugins "
                            "skills/red-hat-konflux-teams/data/repo-owners.yaml",
                  "generated_by": "scripts/gen_konflux_group.py"},
         "components": dict(sorted(components.items()))},
        indent=2, sort_keys=False) + "\n")

    # inventory: the approved repository keys.
    (out / "repositories.yaml").write_text(
        "# Approved repository inventory for the konflux group (ADR-0176).\n"
        "# Generated from konflux-ci/agent-plugins repo-owners.yaml.\n"
        "# Do not edit by hand; re-run scripts/gen_konflux_group.py.\n"
        + yaml.safe_dump({"repositories": sorted(components)},
                         default_flow_style=False, sort_keys=False))

    # mapping: KONFLUX Jira component -> repository keys, via team ownership.
    comp_repos = defaultdict(set)
    for key, team in repo_team.items():
        for comp in (teams.get(team) or {}).get("jira_components") or []:
            comp_repos[comp].add(key)
    mapping = {c: sorted(v) for c, v in sorted(comp_repos.items()) if v}
    (out / "component-repositories.yaml").write_text(
        "# KONFLUX Jira component -> repository keys (ADR-0176 Phase 1 hints).\n"
        "# Derived: component -> owning team (teams/*.yaml jira_components)\n"
        "#          team -> repositories (repo-owners.yaml).\n"
        "# Hints only; Phase 2 confirms or overrides every entry.\n"
        "# Do not edit by hand; re-run scripts/gen_konflux_group.py.\n"
        + yaml.safe_dump({"components": mapping},
                         default_flow_style=False, sort_keys=False))

    # submission routing: repository key -> the owning team's Jira project.
    projects = {}
    for key, team in sorted(repo_team.items()):
        proj = (teams.get(team) or {}).get("jira_project")
        if proj:
            projects[key] = proj
    (out / "repository-projects.yaml").write_text(
        "# Repository key -> submission project for the konflux group.\n"
        "# Derived: repository -> owning team -> that team's jira_project.\n"
        "# Consumed by the descriptor's resolved submission destination.\n"
        "# Do not edit by hand; re-run scripts/gen_konflux_group.py.\n"
        + yaml.safe_dump({"repositories": projects},
                         default_flow_style=False, sort_keys=False))

    print(f"repositories:        {len(components)}")
    print(f"  with an owner:     {len(repo_team)}")
    print(f"  with a project:    {len(projects)}")
    print(f"distinct projects:   {len(set(projects.values()))}")
    print(f"mapped components:   {len(mapping)}")
    if collisions:
        print(f"NAME COLLISIONS ({len(collisions)}), later entry dropped:")
        for key, kept, dropped in collisions:
            print(f"  {key}: kept {kept}, dropped {dropped}")


if __name__ == "__main__":
    main()
